"""The echo checks on a real file tree: what they read, their faults, restarts, and the trial.

Run with pytest from the project root:

    python -m pytest validation_tests/test_no_echo_checks.py

KMUX's frames are read from a temp folder laid out as the mount is. Registration is tested in a
fresh interpreter per profile, since it happens at import. `test_no_echo_db.py` runs the alarm
engine and the stored state against Postgres.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from no_echo_rig import KMUX_SIZE, STEP, XSWR, Rig
from no_echo_support import CBAND_SIZE, ROOT, blank, frame

from backend import fs_products
from backend.alarms.suppression import is_inconclusive
from backend.checks import layer2_backend_radar as lb2
from backend.checks import layer3_echo as echo
from backend.checks import layer4_image as l4
from backend.no_echo import tracker
from backend.no_echo.views import ViewsError


@pytest.fixture(name="rig")
def _rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Rig]:
    monkeypatch.setattr(fs_products, "_backend_root", lambda: str(tmp_path))
    monkeypatch.setattr(lb2, "_lb_last_verdict", {})
    return lambda *alerting: Rig(alerting)


# --- the trial ------------------------------------------------------------


def test_on_trial_every_result_is_a_quiet_skip(rig: Callable[..., Rig]) -> None:
    """Through silence, an alarm and a recovery, nothing but a skip comes out."""

    async def run() -> None:
        it, returned = rig(), []
        for _ in range(16):
            returned.append(await it.feed(blank()))
            it.step()
        for _ in range(3):
            returned.append(await it.feed(frame()))
            it.step()
        returned.append(await it.fleet.run(None))
        assert {r.status for r in returned} == {"skip"}
        assert all(is_inconclusive(r.status, r.payload) for r in returned)
        assert all(r.summary.startswith("on trial, alerts nobody: ") for r in returned)
        assert all(r.payload["on_trial"] for r in returned)
        would = [r.payload["would_return"] for r in returned[:-1]]
        # An hour of silence and one more run, a warning in three, one doubtful run, and back.
        assert would == ["skip"] * 13 + ["warn"] * 3 + ["skip"] + ["pass"] * 2
        alarm = [r.payload["alarm"] for r in returned[:-1]]
        assert alarm == [False] * 12 + [True] * 5 + [False] * 2

    asyncio.run(run())


def test_a_named_radar_alerts_and_the_other_stays_on_trial(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig(XSWR)
        for _ in range(13):
            assert (await it.feed(blank())).status == "skip"
            it.step()
        named = await it.feed(blank())
        other = await it.feed(frame(), radar="XEBY")
        assert named.status == "warn"
        assert "reason" not in named.payload
        assert named.payload["on_trial"] is False
        assert "no echo while it is raining" in named.summary
        assert (other.status, other.payload["would_return"]) == ("skip", "pass")

    asyncio.run(run())


def test_waiting_is_inconclusive_once_the_trial_is_over(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig(XSWR)
        first = await it.feed(blank())
        assert (first.status, first.payload["reason"]) == ("skip", echo.UNDECIDED)
        assert is_inconclusive(first.status, first.payload)
        it.step()
        dry = await it.feed(blank(), rain=False)
        assert is_inconclusive(dry.status, dry.payload)
        assert "can't judge: 0 km² of rain" in dry.summary

    asyncio.run(run())


def test_the_payload_holds_what_a_reader_needs(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        got = await it.feed(frame())
        want = {
            "verdict": "seeing",
            "verdict_at_100_cells": "seeing",
            "rain_cells": 6400,
            "echo_pct": 100.0,
            "typical_pct": 97.0,
            "alarm": False,
        }
        assert {k: got.payload[k] for k in want} == want
        assert set(got.payload["scans"]) == {"radar", "CBAND", "KMUX"}
        assert got.metrics == {"echo_share": 1.0}
        json.dumps(got.payload)

    asyncio.run(run())


# --- two radars -----------------------------------------------------------


def test_two_silent_radars_raise_one_alarm(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig(XSWR, "XEBY")
        assert (await it.fleet.run(None)).status == "skip"
        # Each check's results in the order of a real cycle, with no warning of a radar's own.
        cycles = []
        for _ in range(14):
            own = [await it.feed(blank()), await it.feed(blank(), radar="XEBY")]
            cycles.append([*own, await it.fleet.run(None)])
            assert [r.status for r in own] == ["skip", "skip"]
            it.step()
        one, two, fleet = cycles[-1]
        assert (one.status, one.payload["reason"]) == ("skip", echo.UNDECIDED)
        assert one.payload["silent_with"] == ["XEBY"]
        assert two.status == "skip"
        assert fleet.status == "warn"
        assert fleet.payload["silent"] == ["XEBY", XSWR]
        assert fleet.payload["alarm"] is True
        # In dry weather nothing shows that they are still silent.
        it.step(tracker.SPELL_GAP)
        dry = await it.fleet.run(None)
        assert is_inconclusive(dry.status, dry.payload)

    asyncio.run(run())


def test_the_group_check_waits_for_stored_states(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig(XSWR)
        waiting = await it.fleet.run(None)
        assert is_inconclusive(waiting.status, waiting.payload)
        await it.feed(frame())
        await it.feed(frame(), radar="XEBY")
        assert (await it.fleet.run(None)).status == "pass"

    asyncio.run(run())


def silent_now(it: Rig) -> tracker.State:
    """A radar whose alarm has just opened."""
    began = it.now - tracker.OPEN_AFTER
    return tracker.State(opened=it.now, began=began, last_silent=it.now, silence=tracker.OPEN_AFTER)


@pytest.mark.parametrize("restored", [False, True])
def test_a_group_with_no_named_radar_ends_the_alarm(
    rig: Callable[..., Rig], restored: bool
) -> None:
    """The named radar has left the group, so its alarm has nobody left to hold it open."""
    it = rig(XSWR)
    it.watch.states = {"XEBY": silent_now(it), "XSCR": silent_now(it), XSWR: tracker.State()}
    if restored:
        it.watch.restored = set(it.watch.radars)
    got = asyncio.run(it.fleet.run(None))
    assert got.payload["silent"] == ["XEBY", "XSCR"]
    if restored:
        assert (got.status, got.payload["on_trial"]) == ("pass", False)
    else:
        assert is_inconclusive(got.status, got.payload)


def test_a_group_on_trial_alerts_nobody(rig: Callable[..., Rig]) -> None:
    it = rig()
    it.watch.states = {"XEBY": silent_now(it), XSWR: silent_now(it)}
    got = asyncio.run(it.fleet.run(None))
    assert (got.status, got.payload["would_return"]) == ("skip", "warn")


def test_the_limits_are_the_ones_agreed() -> None:
    """docs/09-radar-no-echo.md states these."""
    assert (echo.CADENCE_S, echo.KMUX_EVERY_S, echo.STATE_QUERY_S) == (300, 240.0, 5.0)
    assert timedelta(minutes=20) == echo.STALE
    assert timedelta(minutes=40) == echo.LOOK_BACK
    assert timedelta(minutes=5) == echo.AHEAD


# --- frames and arrival ---------------------------------------------------


def test_own_pictures_close_an_alarm_through_the_check(rig: Callable[..., Rig]) -> None:
    """The rain is over when the radar comes back, so its own echo has to say so."""

    async def run() -> None:
        it = rig(XSWR)
        statuses = []
        for _ in range(14):
            statuses.append((await it.feed(blank())).status)
            it.step()
        assert statuses.pop() == "warn"
        statuses.clear()
        for _ in range(3):
            statuses.append((await it.feed(frame(), rain=False)).status)
            it.step()
        assert statuses == ["skip", "skip", "pass"]
        assert it.watch.states[XSWR].opened is None

    asyncio.run(run())


def test_readings_are_dated_by_the_radars_own_scan(rig: Callable[..., Rig]) -> None:
    """The witnesses' scans lie minutes to either side, and must not move the hour."""

    async def run() -> None:
        it = rig()
        own, minute = it.now, timedelta(minutes=1)
        await it.watch.take(XSWR, own, blank())
        await it.watch.take("CBAND", own - 2 * minute, frame(CBAND_SIZE))
        await it.watch.frames.offer(echo.KMUX, own + 2 * minute, frame(KMUX_SIZE))
        it.step(2 * minute)
        got = await it.checks[XSWR].run(SimpleNamespace(pool=None))
        assert got.payload["verdict"] == "silent"
        state = it.watch.states[XSWR]
        assert (state.judged, state.began, state.last_silent) == (own, own, own)

    asyncio.run(run())


def test_a_picture_is_used_up_to_the_age_limit(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        await it.watch.take(XSWR, it.now, blank())
        it.now += echo.STALE
        got = await it.checks[XSWR].run(None)
        assert "no recent KMUX picture" in got.summary

    asyncio.run(run())


def test_a_frame_may_be_a_little_ahead(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        await it.watch.take(XSWR, it.now + echo.AHEAD, blank())
        assert not it.watch.frames.wants(XSWR, it.now + echo.AHEAD)

    asyncio.run(run())


@pytest.mark.parametrize(("hour", "days"), [(0, 2), (1, 1), (23, 1)])
def test_yesterdays_folder_is_listed_only_after_midnight(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, hour: int, days: int
) -> None:
    asked = []

    async def listed(*args: object, **_kwargs: object) -> list[object]:
        asked.append(args[2])
        return []

    monkeypatch.setattr(fs_products, "list_moment_frames", listed)
    it = rig()
    it.now = it.now.replace(hour=hour)
    asyncio.run(it.watch.kmux.refresh())
    assert asked == [days]


def test_a_radar_whose_files_stopped_is_not_judged(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        lb2._lb_publish_verdict(XSWR, "SILENT", it.now)
        got = await it.feed(blank())
        assert got.payload["verdict"] == "unjudged"
        assert "its files are not arriving" in got.summary
        assert it.watch.states[XSWR] == tracker.State()

    asyncio.run(run())


def test_an_old_picture_is_not_judged(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        await it.feed(blank())
        it.now += echo.STALE + timedelta(seconds=1)
        got = await it.checks[XSWR].run(None)
        assert "no recent picture of its own" in got.summary

    asyncio.run(run())


def test_a_misdated_frame_is_left_out(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        ahead = it.now + echo.AHEAD + timedelta(minutes=1)
        await it.watch.take(XSWR, ahead, blank())
        assert it.watch.frames.wants(XSWR, ahead)

    asyncio.run(run())


def test_a_bad_frame_is_logged_and_never_raised(
    rig: Callable[..., Rig], caplog: pytest.LogCaptureFixture
) -> None:
    it = rig()
    with caplog.at_level(logging.WARNING):
        asyncio.run(it.watch.take(XSWR, it.now, b"junk"))
        asyncio.run(it.watch.take("KXXX", it.now, b"junk"))
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "XSWR frame of" in caplog.text


def test_image_checks_hand_their_frames_over(
    rig: Callable[..., Rig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole path: a frame on the mount, read once by L4, reaches the watch."""
    it = rig()
    monkeypatch.setattr(l4, "FRAME_TAKERS", [it.watch.take])
    monkeypatch.setattr(fs_products, "available", lambda: True)
    folder = Path(fs_products.plots_dir(XSWR, "Reflectivity", it.now))
    folder.mkdir(parents=True)
    name = fs_products.plot_folder(XSWR)
    (folder / f"{name}_CorrReflectivity_{it.now:%Y%m%d-%H%M}.png").write_bytes(frame())
    reads = []
    real = fs_products.read_moment_image

    async def counted(*args: Any) -> object:
        reads.append(args)
        return await real(*args)

    monkeypatch.setattr(fs_products, "read_moment_image", counted)
    check = l4.Layer4ImageCheck(kind="xband", identifier=XSWR)
    got = asyncio.run(check.run(SimpleNamespace(pool=None)))
    assert got.status in ("pass", "warn")
    assert it.watch.frames.cells(XSWR, it.now, XSWR).echo.all()
    assert len(reads) == 1


# --- reading KMUX ---------------------------------------------------------


def test_kmux_is_read_from_the_mount_and_once_per_scan(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        it = rig()
        reads: list[str] = []
        real = fs_products.read_moment_image

        async def counted(*args: Any) -> object:
            reads.append(args[2])
            return await real(*args)

        monkeypatch.setattr(fs_products, "read_moment_image", counted)
        path = it.put_kmux(it.now, frame(KMUX_SIZE))
        # A render in progress, and the colorbar the folder carries.
        path.with_name(path.name + ".123.tmp.png").write_bytes(b"")
        path.with_name("KMUX_Reflectivity_0.5_colorbar.png").write_bytes(b"")
        await asyncio.gather(*(it.watch.kmux.refresh() for _ in range(6)))
        assert it.watch.kmux.problem is None
        assert it.watch.frames.cells(echo.KMUX, it.now, XSWR).rain.all()
        it.tick += echo.KMUX_EVERY_S - 1
        it.put_kmux(it.now + timedelta(minutes=1), frame(KMUX_SIZE))
        await it.watch.kmux.refresh()
        assert len(reads) == 1
        it.tick += 1
        await it.watch.kmux.refresh()
        it.tick += echo.KMUX_EVERY_S
        await it.watch.kmux.refresh()
        assert len(reads) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (TimeoutError(), "KMUX read timed out"),
        (OSError(116, "Stale file handle"), "KMUX read failed: OSError"),
        (KeyError("KMUX"), "KMUX read failed: KeyError"),
    ],
)
def test_a_failed_kmux_read_is_reported_and_recovers(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch, error: Exception, says: str
) -> None:
    async def run() -> None:
        it = rig()
        await it.watch.take(XSWR, it.now, blank())
        await it.watch.take("CBAND", it.now, frame(CBAND_SIZE))
        it.put_kmux(it.now, frame(KMUX_SIZE))
        with monkeypatch.context() as broken:

            async def fail(*_args: object, **_kwargs: object) -> None:
                raise error

            broken.setattr(fs_products, "list_moment_frames", fail)
            got = await it.checks[XSWR].run(None)
        assert got.payload["verdict"] == "unjudged"
        assert says in got.summary
        it.tick += echo.KMUX_EVERY_S
        assert (await it.checks[XSWR].run(None)).payload["verdict"] == "silent"
        assert it.watch.kmux.problem is None

    asyncio.run(run())


def test_missing_and_damaged_kmux_pictures_are_reported(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it = rig()
        await it.watch.kmux.refresh()
        assert it.watch.kmux.problem == "no recent KMUX picture"
        for content in (b"", b"\x89PNG\r\n\x1a\n" + b"\0" * 50):
            it.step()
            it.put_kmux(it.now, content)
            await it.watch.kmux.refresh()
            assert it.watch.kmux.problem is not None
            assert "KMUX" in it.watch.kmux.problem

    asyncio.run(run())


def test_a_hung_mount_does_not_hold_the_check(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    release = threading.Event()
    monkeypatch.setattr(fs_products, "FS_TIMEOUT_S", 0.2)
    monkeypatch.setattr(
        fs_products, "_list_frames_blocking", lambda *_: (release.wait(20) and []) or []
    )

    async def run() -> None:
        it = rig()
        async with asyncio.timeout(5):
            await it.watch.kmux.refresh()
        assert it.watch.kmux.problem == "KMUX read timed out"
        release.set()

    asyncio.run(run())


# --- restarts -------------------------------------------------------------


class Pool:
    """A pool that answers one query, or fails."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.asked = 0

    async def fetchval(self, _sql: str, check_id: str, target: str) -> object:
        assert (check_id, target) == ("layer3.echo.XSWR", XSWR)
        self.asked += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def stored(now: datetime) -> dict[str, Any]:
    """The state of a radar whose alarm has been open for an hour."""
    began = now - timedelta(hours=2)
    state = tracker.State(
        judged=now - STEP,
        began=began,
        last_silent=now - STEP,
        silence=timedelta(hours=2),
        opened=began + timedelta(hours=1),
    )
    return tracker.dump_state(state)


@pytest.mark.parametrize("as_text", [False, True])
def test_an_open_alarm_survives_a_restart(rig: Callable[..., Rig], as_text: bool) -> None:
    async def run() -> None:
        it = rig(XSWR)
        kept = stored(it.now)
        pool = Pool(json.dumps(kept) if as_text else kept)
        ctx = SimpleNamespace(pool=pool)
        first = await it.checks[XSWR].run(ctx)
        # No picture yet, so it can't judge, and the alarm must stay open.
        assert first.payload["alarm"] is True
        assert is_inconclusive(first.status, first.payload)
        await it.feed(blank())
        assert (await it.checks[XSWR].run(ctx)).status == "warn"
        assert pool.asked == 1

    asyncio.run(run())


def test_a_failed_state_read_is_tried_again_and_stores_nothing(rig: Callable[..., Rig]) -> None:
    """Storing a fresh state here would lose the open alarm for good."""

    async def run() -> None:
        it = rig(XSWR)
        ctx = SimpleNamespace(pool=Pool(ConnectionError("down"), stored(it.now)))
        # One reading with echo closes no alarm, and here an open one can't be known of.
        await it.publish(frame())
        first = await it.checks[XSWR].run(ctx)
        assert is_inconclusive(first.status, first.payload)
        assert "stored state has not been read" in first.summary
        assert first.payload["verdict"] == "seeing"
        assert not {"state", "alarm"} & set(first.payload)
        second = await it.checks[XSWR].run(ctx)
        assert second.payload["alarm"] is True
        assert "state" in second.payload

    asyncio.run(run())


def test_a_hung_database_does_not_hold_the_check(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Hung:
        async def fetchval(self, *_args: object) -> None:
            await asyncio.sleep(60)

    monkeypatch.setattr(echo, "STATE_QUERY_S", 0.1)

    async def run() -> None:
        async with asyncio.timeout(5):
            got = await rig().checks[XSWR].run(SimpleNamespace(pool=Hung()))
        assert "state" not in got.payload

    asyncio.run(run())


def test_a_damaged_or_future_state_starts_fresh(
    rig: Callable[..., Rig], caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        for bad in ({"judged": 5}, stored(rig().now + timedelta(days=1))):
            it = rig()
            got = await it.checks[XSWR].run(SimpleNamespace(pool=Pool(bad)))
            assert got.payload["alarm"] is False
            assert "state" in got.payload

    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
    assert caplog.text.count("starts fresh") == 2


# --- registration and settings --------------------------------------------


def registered(**env: str) -> dict[str, Any]:
    """What a fresh interpreter registers under some settings."""
    code = (
        "import json, backend.checks\n"
        "from backend.registry import CHECKS\n"
        "from backend.checks import layer3_echo as e, layer4_image as l4\n"
        "from backend.check_labels import pretty_check_label as p\n"
        "ids = sorted(i for i in CHECKS if i.startswith('layer3.echo.'))\n"
        "print('@@' + json.dumps({'ids': ids, 'takers': len(l4.FRAME_TAKERS),\n"
        "  'labels': [p(i, CHECKS[i].target) for i in ids],\n"
        "  'alerting': sorted(e.WATCH.alerting) if e.WATCH else None}))\n"
    )
    base = {k: v for k, v in os.environ.items() if not k.startswith("SENTINEL_")}
    done = subprocess.run(  # noqa: S603  our own interpreter and code
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=50,
        check=False,
        env={**base, "SENTINEL_DB_URL": "postgresql://unused/unused", **env},
    )
    line = [text for text in done.stdout.splitlines() if text.startswith("@@")]
    assert line, done.stderr[-2000:]
    return {**json.loads(line[0][2:]), "log": done.stderr}


FIVE = [f"layer3.echo.{r}" for r in ("XEBY", "XSCR", "XSCV", "XSCW", "XSWR")]


def test_aqpi_with_a_mount_registers_six_checks_all_on_trial() -> None:
    got = registered(SENTINEL_BACKEND_ROOT="/mount")
    assert got["ids"] == [*FIVE, "layer3.echo.fleet"]
    assert got["alerting"] == []
    assert got["takers"] == 1
    assert got["labels"][0] == "XEBY — echo in rain"
    assert got["labels"][-1] == "Radars — echo in rain"


@pytest.mark.parametrize(
    "env", [{}, {"SENTINEL_PROFILE": "xqpi", "SENTINEL_BACKEND_ROOT": "/mount"}]
)
def test_other_deployments_register_none(env: dict[str, str]) -> None:
    got = registered(**env)
    assert (got["ids"], got["alerting"], got["takers"]) == ([], None, 0)


def test_the_setting_ends_the_trial_of_the_radars_it_names() -> None:
    got = registered(
        SENTINEL_BACKEND_ROOT="/mount", SENTINEL_NO_ECHO_ALERT_RADARS=" xswr, XEBY CBAND,all"
    )
    assert got["alerting"] == ["XEBY", "XSWR"]
    assert "names ALL, CBAND, which has no echo check" in got["log"]


def test_the_report_and_the_reprocess_tools_leave_these_rows_alone(
    rig: Callable[..., Rig],
) -> None:
    from backend import digest, reprocess_engine

    prefixes = [
        str(family[source][0])
        for family in digest._FAMILIES.values()
        for source in ("frontend", "backend")
    ]
    assert prefixes
    assert not any(i.startswith(p) for i in [*FIVE, echo.FLEET_ID] for p in prefixes)
    got = asyncio.run(rig(XSWR).feed(blank()))
    row = {"check_id": got.check_id, "status": got.status, "payload": got.payload}
    assert reprocess_engine._reverdict_lb3(row) is None


def test_a_broken_view_file_loses_only_these_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise ViewsError("broken")

    monkeypatch.setattr(echo, "load_views", fail)
    assert echo.make_watch({XSWR: "swyr"}, frozenset()) is None
