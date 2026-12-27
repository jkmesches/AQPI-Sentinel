"""The fleet alarm opens after 5 unbroken minutes with all radars silent, and not before.

    python -m pytest validation_tests/test_fleet_hold.py

Each test plays a trace of fleet readings through the real check and the real alarm engine, with a
store that keeps the runs in memory. The route's hold-down is 30 min, as measured in production.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")
os.environ.setdefault("SENTINEL_BACKEND_ROOT", "/backend/projects/aqpi/XBand/web-files")
os.environ.setdefault("SENTINEL_SSCB_ROOT", "/sscb")

from backend.alarms.engine import AlarmEngine
from backend.alarms.models import AlertsConfig
from backend.alarms.suppression import is_inconclusive
from backend.checks import layer2_backend_radar as lb2
from backend.checks import layer2_radar as l2
from backend.checks.base import HOLD_MET, CheckResult, utcnow

START = utcnow().replace(microsecond=0)
ROUTE_HOLD_MIN = 30
CADENCE_S = lb2.Layer2BackendFleetCheck.cadence_s
RADARS = sorted(lb2.LB_FLEET)
SILENT = len(RADARS)


class MemoryStore:
    """The parts of the store the engine uses, over runs and alarms kept in memory."""

    def __init__(self) -> None:
        """Start with no runs and no alarms."""
        self.runs: list[CheckResult] = []
        self.alarms: list[dict[str, Any]] = []

    async def find_open_alarm(self, _check_id: str, _target: str) -> dict[str, Any] | None:
        """The open alarm, if there is one."""
        return next((a for a in self.alarms if a["closed_at"] is None), None)

    async def non_pass_streak_start(self, _check_id: str, _target: str) -> datetime | None:
        """When the unbroken non-pass runs at the end of the record began."""
        began = None
        for run in reversed(self.runs):
            if is_inconclusive(run.status, run.payload):
                continue
            if run.status in ("pass", "skip"):
                break
            began = run.finished_at
        return began

    async def latest_per_check_map(self) -> dict[str, dict[str, str]]:
        """No other check has run."""
        return {}

    async def open_alarm(self, **row: Any) -> int:  # noqa: ANN401  mirrors the store's columns
        """Store an alarm and return its id."""
        self.alarms.append({**row, "id": len(self.alarms) + 1, "closed_at": None})
        return len(self.alarms)

    async def fetch_alarm(self, alarm_id: int) -> dict[str, Any]:
        """One alarm by id."""
        return self.alarms[alarm_id - 1]

    async def close_alarm(self, alarm_id: int, when: datetime) -> None:
        """Close an alarm."""
        self.alarms[alarm_id - 1]["closed_at"] = when


class Fleet:
    """The real check and engine on a clock the test moves."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Start a fleet with no readings at minute 0."""
        self.now = START
        self.store = MemoryStore()
        self.engine = AlarmEngine(
            self.store,
            AlertsConfig.model_validate(
                {
                    "receivers": [{"name": "r", "console": True}],
                    "policies": [{"name": "p", "steps": [{"receivers": ["r"]}]}],
                    "routes": [
                        {
                            "match": {"check_id": lb2.LB_FLEET_CHECK_ID},
                            "policy": "p",
                            "hold_down": f"{ROUTE_HOLD_MIN}m",
                        }
                    ],
                }
            ),
        )
        self.elapsed_s = 0.0
        monkeypatch.setattr(lb2, "utcnow", lambda: self.now)
        monkeypatch.setattr(lb2, "monotonic", lambda: self.elapsed_s)
        lb2._reset_lb_fleet_state()

    def read(self, silent: int, *, after_s: float = CADENCE_S, reporting: int = SILENT) -> bool:
        """Advance the clock, take one reading and evaluate it.

        Args:
            silent: How many radars are silent.
            after_s: Seconds since the reading before.
            reporting: How many radars published a verdict at all.

        Returns:
            Whether the check set HOLD_MET.
        """
        self.now += timedelta(seconds=after_s)
        self.elapsed_s += after_s
        lb2._lb_last_verdict.clear()
        for i, radar in enumerate(RADARS[:reporting]):
            lb2._lb_publish_verdict(radar, "SILENT" if i < silent else "ARRIVING", self.now)
        result = asyncio.run(self._run())
        return result.payload.get(HOLD_MET) is True

    async def _run(self) -> CheckResult:
        """One run, stored and evaluated in the scheduler's order."""
        result = await lb2.Layer2BackendFleetCheck().run(None)
        self.store.runs.append(result)
        await self.engine.evaluate(result)
        return result

    @property
    def opened_min(self) -> list[float]:
        """Minutes from the first silent run to each alarm's opening."""
        first = next(r.finished_at for r in self.store.runs if r.status == "fail")
        return [(a["opened_at"] - first).total_seconds() / 60 for a in self.store.alarms]


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    """A fleet with one healthy reading behind it."""
    made = Fleet(monkeypatch)
    _ = made.read(0)
    return made


def test_all_silent_opens_at_the_first_reading_past_five_minutes(fleet: Fleet) -> None:
    """With readings 2 min apart that is the fourth, 6 min after the first."""
    assert [fleet.read(SILENT) for _ in range(4)] == [False, False, False, True]
    assert fleet.opened_min == [6.0]


def test_a_stall_that_ends_at_four_minutes_never_opens(fleet: Fleet) -> None:
    """The storage stall of 2026-12-26: 5/5 for 4 min, then a recovery held by the dwell."""
    for silent in (5, 5, 5, 3, 0, 0, 0, 0, 0, 0):
        _ = fleet.read(silent)
    assert fleet.store.alarms == []


def test_one_radar_back_restarts_the_five_minutes(fleet: Fleet) -> None:
    """Silence before a 4/5 reading does not count toward the hold."""
    met = [fleet.read(n) for n in (5, 5, 5, 4, 5, 5, 5, 5)]
    assert met == [False] * 7 + [True]


def test_four_of_five_waits_for_the_route(fleet: Fleet) -> None:
    """A partial outage keeps the route's own hold-down."""
    for _ in range(17):
        assert not fleet.read(4)
    assert fleet.opened_min == [ROUTE_HOLD_MIN]


def test_the_early_alarm_is_the_only_one_and_stays_until_recovery(fleet: Fleet) -> None:
    """Partial recoveries, the route's hold-down and more silence open no second alarm."""
    for silent in [5] * 6 + [4] * 3 + [5] * 12 + [2] * 2:
        _ = fleet.read(silent)
    assert fleet.opened_min == [6.0]
    assert fleet.store.alarms[0]["closed_at"] is None
    for _ in range(8):
        _ = fleet.read(0)
    assert len(fleet.store.alarms) == 1
    assert fleet.store.alarms[0]["closed_at"] is not None


@pytest.mark.parametrize(
    ("gap_s", "met"), [(180.0, True), (181.0, False), (299.0, False), (3600.0, False)]
)
def test_a_long_gap_between_readings_restarts_the_run(
    fleet: Fleet,
    gap_s: float,
    met: bool,  # noqa: FBT001  a parameter column
) -> None:
    """Nothing is known about a gap longer than a verdict stays usable, 180 s."""
    _ = fleet.read(SILENT)
    _ = fleet.read(SILENT, after_s=120)
    assert fleet.read(SILENT, after_s=gap_s) is met


@pytest.mark.parametrize("step_s", [170, 3600, -3600])
def test_a_wall_clock_step_is_not_silence(fleet: Fleet, step_s: float) -> None:
    """The hold still takes its full time after the clock moves."""
    _ = fleet.read(SILENT)
    fleet.now += timedelta(seconds=step_s)
    assert [fleet.read(SILENT) for _ in range(3)] == [False, False, True]


@pytest.mark.parametrize(("last_s", "met"), [(59.0, False), (60.0, True), (61.0, True)])
def test_the_limit_itself_counts(fleet: Fleet, last_s: float, met: bool) -> None:  # noqa: FBT001  a parameter column
    """The hold is met at 300 s, not after it."""
    for _ in range(3):
        _ = fleet.read(SILENT)
    assert fleet.read(SILENT, after_s=last_s) is met


@pytest.mark.parametrize("reporting", [0, 2, 4])
def test_missing_verdicts_end_the_run(fleet: Fleet, reporting: int) -> None:
    """A radar that stopped reporting was not seen to be silent."""
    for _ in range(3):
        _ = fleet.read(SILENT)
    assert not fleet.read(reporting, reporting=reporting)
    assert not fleet.read(SILENT)


def test_a_restart_during_an_outage_opens_no_second_alarm(fleet: Fleet) -> None:
    """The first run after a restart often comes before the radars' own, and is a skip."""
    for _ in range(6):
        _ = fleet.read(SILENT)
    lb2._reset_lb_fleet_state()
    _ = fleet.read(0, reporting=0)
    assert fleet.store.runs[-1].status == "skip"
    for _ in range(6):
        _ = fleet.read(SILENT)
    assert fleet.opened_min == [6.0]
    assert fleet.store.alarms[0]["closed_at"] is None


def test_after_a_restart_the_route_still_counts_from_the_first_failure(fleet: Fleet) -> None:
    """A partial outage opens at the route's 30 min, with a restart in the middle of it."""
    for _ in range(8):
        _ = fleet.read(4)
    lb2._reset_lb_fleet_state()
    _ = fleet.read(0, reporting=0)
    for _ in range(8):
        _ = fleet.read(4)
    assert fleet.opened_min == [ROUTE_HOLD_MIN]


def test_after_a_restart_the_early_opening_takes_one_more_hold(fleet: Fleet) -> None:
    """The timed run is kept in memory only."""
    for _ in range(3):
        _ = fleet.read(SILENT)
    lb2._reset_lb_fleet_state()
    assert [fleet.read(SILENT) for _ in range(4)] == [False, False, False, True]


def test_a_restart_keeps_the_radarca_fleet_alarm_open(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first skip after a restart, for the check on radarca's side."""
    monkeypatch.setattr(l2, "utcnow", lambda: fleet.now)
    fleet.store.runs.clear()

    def read(verdict: str | None) -> str:
        """Take one reading with all radars at one verdict, or with none reporting."""
        fleet.now += timedelta(seconds=CADENCE_S)
        if verdict is not None:
            for radar in sorted(l2.XBAND_FLEET):
                l2._publish_verdict(radar, verdict, fleet.now)
        result = asyncio.run(l2.Layer2XbandFleet().run(None))
        fleet.store.runs.append(result)
        asyncio.run(fleet.engine.evaluate(result))
        return result.status

    l2._reset_fleet_state()
    assert {read("GHOST_UP") for _ in range(17)} == {"fail"}
    l2._reset_fleet_state()
    assert read(None) == "skip"
    assert {read("GHOST_UP") for _ in range(17)} == {"fail"}
    assert [a["closed_at"] for a in fleet.store.alarms] == [None]
    l2._reset_fleet_state()
    assert read("HEALTHY") == "pass"
    assert fleet.store.alarms[0]["closed_at"] is not None
    l2._reset_fleet_state()


@pytest.mark.parametrize("value", [False, None, "true", 1])
def test_only_true_skips_the_hold_down(fleet: Fleet, value: object) -> None:
    """Any other value under the key leaves the route in charge."""
    result = CheckResult(
        "layer1.product.x", "x", "L1", "fail", START, START, "s", {HOLD_MET: value}
    )
    fleet.store.runs.append(result)
    asyncio.run(fleet.engine.evaluate(result))
    assert fleet.store.alarms == []
