"""Layer-3 echo: does an X-band radar see the rain that falls over it?

A radar can keep sending files on time and still see nothing, because its
transmitter, receiver or processing has failed. Arrival (LB2) and image
quality (L4) both pass then. On 2026-12-21 one did that for 11.6 hours of
steady rain. These checks compare each X-band with the C-band and KMUX on the
ground the radar normally sees (backend.no_echo).

=== What they read ===

The X-band and C-band frames come from the L4 checks, which have read them
already (layer4_image.FRAME_TAKERS). The one new read is KMUX's newest frame,
at most once in KMUX_EVERY_S for all of these checks together.

=== On trial ===

A radar on trial always returns a skip, whatever it found, and the payload
says what it would have returned. The trial has no end date. Naming a radar in
SENTINEL_NO_ECHO_ALERT_RADARS ends it for that radar, and nothing else does.
See docs/09-radar-no-echo.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Final, TypeAlias

from typing_extensions import override

from .. import fs_products as _fs  # noqa: TID252  file convention
from ..config import (  # noqa: TID252  file convention
    BACKEND_SOURCE,
    L4_MOMENT,
    NEXRAD_SITES,
    RADAR_FOLDER,
    SETTINGS,
)
from ..no_echo import tracker  # noqa: TID252  file convention
from ..no_echo.frames import FrameStore  # noqa: TID252  file convention
from ..no_echo.report import Case, Finding, find, find_together  # noqa: TID252  file convention
from ..no_echo.rule import Reading, judge, own_echo, pick  # noqa: TID252  file convention
from ..no_echo.views import Views, ViewsError, load_views  # noqa: TID252  file convention
from ..registry import register  # noqa: TID252  file convention
from . import layer2_backend_radar as _lb2
from . import layer4_image as _l4
from .base import Check, CheckResult, utcnow

log = logging.getLogger(__name__)

# Scan times of the radar's own frame, the C-band's and KMUX's.
Scans: TypeAlias = tuple[datetime, datetime, datetime]

CBAND: Final = "CBAND"
KMUX: Final = "KMUX"
FLEET_ID: Final = "layer3.echo.fleet"
# Skip reasons, both inconclusive (alarms.suppression): neither opens nor
# closes an alarm.
UNDECIDED: Final = "echo_undecided"
ON_TRIAL: Final = "echo_on_trial"
_TRIAL_PREFIX: Final = "on trial, alerts nobody: "

CADENCE_S: Final = 300
# KMUX publishes a frame about every 5 minutes.
KMUX_EVERY_S: Final = 240.0
# A radar's frame older than this belongs to the arrival checks. In December
# 2026, 95% of X-band frames were read within 9 minutes of their scan.
STALE: Final = timedelta(minutes=20)
# How far back a set of frames may lie, since KMUX's arrive last.
LOOK_BACK: Final = timedelta(minutes=40)
# A frame dated further ahead than this is misdated, and taking it would block
# the real ones behind it.
AHEAD: Final = timedelta(minutes=5)
STATE_QUERY_S: Final = 5.0

_STATE_SQL: Final = """
    SELECT payload->'state' FROM check_runs
     WHERE check_id = $1 AND target = $2 AND payload ? 'state'
     ORDER BY started_at DESC LIMIT 1
"""


def dated_ahead(scan: datetime, now: datetime) -> bool:
    """Tell whether a scan time lies too far in the future to be real."""
    return scan - now > AHEAD


class KmuxReader:
    """Reads KMUX's newest frame off the mount, once for all the echo checks."""

    def __init__(
        self, frames: FrameStore, clock: Callable[[], datetime], ticks: Callable[[], float]
    ) -> None:
        """Start with nothing read.

        Args:
            frames: Where the frames go.
            clock: The time now.
            ticks: A clock that never steps, for spacing the reads.
        """
        # Why the last read gave no frame, or None. A radar can't be judged
        # without the second witness, so the checks report it.
        self.problem: str | None = None
        self._frames = frames
        self._now = clock
        self._ticks = ticks
        self._read_at: float | None = None
        self._lock = asyncio.Lock()

    async def refresh(self) -> None:
        """Read the newest frame if it is new and the last read is old."""
        async with self._lock:
            tick = self._ticks()
            if self._read_at is not None and tick - self._read_at < KMUX_EVERY_S:
                return
            self._read_at = tick
            try:
                self.problem = await self._read()
            except TimeoutError:
                self.problem = "KMUX read timed out"
            except (OSError, ValueError, KeyError) as e:
                self.problem = f"KMUX read failed: {type(e).__name__}"
                log.warning("echo: KMUX read failed: %s", e)
            except Exception as e:
                # The decoder raises more than it documents, struct.error and
                # IndexError among them, on a file with a malformed chunk.
                self.problem = f"KMUX read failed: {type(e).__name__}"
                log.exception("echo: KMUX read failed")

    async def _read(self) -> str | None:
        """Read the newest frame, or say why there is none."""
        now = self._now()
        # Yesterday's folder only matters while it can hold a recent frame.
        days = 2 if now.hour == 0 else 1
        listed = await _fs.list_moment_frames(
            KMUX, L4_MOMENT, days, window_s=LOOK_BACK.total_seconds()
        )
        frames = [(scan, name) for scan, name in listed if not dated_ahead(scan, now)]
        if not frames:
            return "no recent KMUX picture"
        scan, name = frames[-1]
        if self._frames.wants(KMUX, scan):
            got = await _fs.read_moment_image(KMUX, L4_MOMENT, name, scan)
            if got.status_code != 200:
                return f"KMUX picture unreadable (HTTP {got.status_code})"
            await self._frames.offer(KMUX, scan, got.content)
        return None


class Watch:
    """What the echo checks share: the frames, KMUX's reader and the states."""

    def __init__(
        self,
        views: Views,
        radars: frozenset[str],
        alerting: frozenset[str],
        *,
        clock: Callable[[], datetime] = utcnow,
        ticks: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start with no frames.

        Args:
            views: The learned views and positions.
            radars: The X-bands to judge.
            alerting: The ones whose trial has ended.
            clock: The time now.
            ticks: A clock that never steps, for spacing the KMUX reads.
        """
        self.views = views
        self.radars = radars
        self.alerting = alerting & radars
        self.states: dict[str, tracker.State] = {r: tracker.State() for r in sorted(radars)}
        # The radars whose stored state has been taken up since the start.
        self.restored: set[str] = set()
        self.now = clock
        self.frames = FrameStore(views.sites, radars)
        self.kmux = KmuxReader(self.frames, clock, ticks)

    async def take(self, radar: str, scan: datetime, content: bytes) -> None:
        """Keep a frame another check has read.

        This runs inside the image checks, whose results must not depend on
        it, so any error is logged here and none is raised.

        Args:
            radar: The radar's id. One that is not watched is ignored.
            scan: The frame's scan time.
            content: The PNG.
        """
        try:
            if radar != KMUX and not dated_ahead(scan, self.now()):
                await self.frames.offer(radar, scan, content)
        except ValueError as e:
            log.warning("echo: %s frame of %s left out: %s", radar, scan, e)
        except Exception:
            log.exception("echo: %s frame of %s left out", radar, scan)

    def usable(self, state: tracker.State) -> bool:
        """Tell whether a stored state has no time ahead of now."""
        times = (state.judged, state.framed, state.last_silent)
        return not any(t is not None and dated_ahead(t, self.now()) for t in times)


class _TrialCheck(Check, ABC):
    """A check that may not alert while its trial lasts, whatever happens in it.

    The scheduler records an error for a check that raises, and the alarm
    engine opens an alarm on it. No later run of a check on trial could close
    that alarm, since its skips close none. So no exception leaves `run`.
    """

    stage = "LB3"
    cadence_s = CADENCE_S

    @property
    @abstractmethod
    def _may_alert(self) -> bool:
        """Whether a result may be returned as it is."""

    @abstractmethod
    async def _judge(self, ctx: Any) -> CheckResult:  # noqa: ANN401  the scheduler's context
        """Do the work, and return what the check would say with no trial."""

    @override
    async def run(self, ctx: Any) -> CheckResult:
        """Judge, and say so only when the trial is over.

        Args:
            ctx: The scheduler's context, for the pool.

        Returns:
            The result, or an inconclusive skip when judging failed.
        """
        t0, trial = utcnow(), not self._may_alert
        try:
            result = await self._judge(ctx)
            return on_trial(result) if trial else result
        except Exception as err:
            log.exception("echo: %s failed", self.id)
            return _failed(self, t0, err, trial=trial)


class EchoCheck(_TrialCheck):
    """Does this radar show echo where the C-band and KMUX both show rain?"""

    def __init__(self, radar_id: str, watch: Watch) -> None:
        """Watch one radar.

        Args:
            radar_id: An X-band in the watch's views.
            watch: What the echo checks share.
        """
        self.radar_id = radar_id
        self.id = f"layer3.echo.{radar_id}"
        self.target = radar_id
        self.source_tag, self.source_label = BACKEND_SOURCE
        # A radar that has stopped sending belongs to its arrival check.
        self.depends_on = [f"layer2.backend.{radar_id}"]
        self._watch = watch

    @property
    @override
    def _may_alert(self) -> bool:
        return self.radar_id in self._watch.alerting

    async def _restore(self, pool: Any | None) -> None:  # noqa: ANN401  asyncpg's pool
        """Take up the state the last run stored, once after a restart.

        A failed read is tried again at the next run. A state that was read
        and can't be used is dropped, and the radar then starts fresh.
        """
        if self.radar_id in self._watch.restored:
            return
        stored = None
        if pool is not None:
            try:
                async with asyncio.timeout(STATE_QUERY_S):
                    stored = await pool.fetchval(_STATE_SQL, self.id, self.target)
            except Exception:
                log.exception("echo: %s state not read, trying again next run", self.radar_id)
                return
        self._watch.restored.add(self.radar_id)
        if stored is None:
            return
        try:
            state = tracker.load_state(json.loads(stored) if isinstance(stored, str) else stored)
        except ValueError as e:
            log.warning("echo: %s starts fresh: %s", self.radar_id, e)
            return
        if self._watch.usable(state):
            self._watch.states[self.radar_id] = state
        else:
            log.warning("echo: %s starts fresh: its state is dated ahead", self.radar_id)

    def _blocked(self, now: datetime, scans: list[datetime]) -> str | None:
        """Why the radar's own frames can't be used, or None."""
        arrival = _lb2._lb_fresh(now).get(self.radar_id)  # noqa: SLF001  the fleet check's reader
        if arrival in _lb2.LB_SYSTEMIC_VERDICTS:
            return "its files are not arriving"
        if not scans or now - scans[-1] > STALE:
            return "no recent picture of its own"
        return None

    def _advance(self, now: datetime) -> tuple[Reading | None, Scans | None, str]:
        """Judge the newest set of frames and update the state.

        Args:
            now: The time now.

        Returns:
            The reading and its scan times, both None without a set, and then
            why there is none.
        """
        watch, radar = self._watch, self.radar_id
        view, span = watch.views.radars[radar], (now - LOOK_BACK, now + AHEAD)
        scans = watch.frames.scans(radar, *span)
        if blocked := self._blocked(now, scans):
            return None, None, blocked
        state, reading, why = watch.states[radar], None, ""
        times = pick(scans, watch.frames.scans(CBAND, *span), watch.frames.scans(KMUX, *span))
        if times is None:
            why = watch.kmux.problem or "no C-band and KMUX pictures within 5 minutes of its own"
        else:
            own, cband, kmux = (
                watch.frames.cells(name, scan, radar)
                for name, scan in zip((radar, CBAND, KMUX), times, strict=True)
            )
            reading = judge(own, cband, kmux, view)
            state = tracker.add_reading(state, times[0], reading.verdict)
        for scan in scans:
            cells = own_echo(watch.frames.cells(radar, scan, radar), view)
            state = tracker.add_frame(state, scan, cells)
        watch.states[radar] = state
        return reading, times, why

    @override
    async def _judge(self, ctx: Any) -> CheckResult:
        t0, watch, radar = utcnow(), self._watch, self.radar_id
        await self._restore(getattr(ctx, "pool", None))
        await watch.kmux.refresh()
        now = watch.now()
        reading, scans, why = self._advance(now)
        state, together = watch.states[radar], tracker.shared(watch.states)
        typical = watch.views.radars[radar].typical
        payload = {
            **_describe(reading, scans),
            "typical_pct": round(100 * typical, 1),
            "silent_with": sorted(together - {radar}) if radar in together else [],
        }
        if radar in watch.restored:
            # Stored only once the old state was read, or a failed read after
            # a restart would write a fresh state over an open alarm.
            payload |= {"alarm": state.opened is not None, "state": tracker.dump_state(state)}
            found = find(Case(radar, state, reading, why, together, typical, now))
        else:
            # An alarm may be open, and a fresh state would close it too soon.
            found = Finding("skip", "can't judge: its stored state has not been read yet")
        result = _result(self, t0, found, payload)
        if reading is not None and reading.share is not None and reading.verdict != "unjudged":
            result.metrics["echo_share"] = reading.share
        return result


class EchoFleetCheck(_TrialCheck):
    """Did two or more radars go silent together, which points at processing?"""

    id = FLEET_ID
    target = "echo-fleet"

    def __init__(self, watch: Watch) -> None:
        """Watch the radars of `watch`."""
        self.source_tag, self.source_label = BACKEND_SOURCE
        self._watch = watch

    @property
    @override
    def _may_alert(self) -> bool:
        return bool(self._watch.alerting)

    @override
    async def _judge(self, ctx: Any) -> CheckResult:
        _ = ctx
        watch, now = self._watch, self._watch.now()
        together = tracker.shared(watch.states)
        still = [r for r in together if tracker.lasting(watch.states[r], now)]
        found = find_together(together, lasting=len(still) > 1)
        if together and watch.alerting and not watch.alerting & together:
            # A skip would keep an alarm open that no longer holds a radar
            # that may alert.
            found = Finding(
                "pass", f"{' and '.join(sorted(together))} fell silent together, all on trial"
            )
        if found.status == "pass" and watch.restored != watch.radars:
            # A pass here would close an alarm that was open before a restart.
            found = Finding("skip", "waiting for the radars' stored states")
        payload = {"silent": sorted(together), "alarm": bool(together)}
        return _result(self, utcnow(), found, payload)


def _describe(reading: Reading | None, scans: Scans | None) -> dict[str, Any]:
    """A reading as payload fields."""
    if reading is None or scans is None:
        return {"verdict": "unjudged"}
    return {
        "verdict": reading.verdict,
        "verdict_at_100_cells": reading.compare,
        "rain_cells": reading.cells,
        "cband_rain_cells": reading.first_rain,
        "kmux_rain_cells": reading.second_rain,
        "echo_pct": None if reading.share is None else round(100 * reading.share, 1),
        "scans": {
            name: scan.isoformat() for name, scan in zip(("radar", CBAND, KMUX), scans, strict=True)
        },
    }


def _result(check: Check, t0: datetime, found: Finding, payload: dict[str, Any]) -> CheckResult:
    """Build the result a check returns once its trial is over."""
    payload = {**payload, "on_trial": False}
    if found.status == "skip":
        payload["reason"] = UNDECIDED
    return CheckResult(
        check_id=check.id,
        target=check.target,
        stage=check.stage,
        status=found.status,
        started_at=t0,
        finished_at=utcnow(),
        summary=found.summary,
        payload=payload,
    )


def on_trial(result: CheckResult) -> CheckResult:
    """Turn a result into the skip a check on trial returns.

    Args:
        result: What the check would have returned.

    Returns:
        A skip that opens and closes no alarm, with that status in its payload.
    """
    return CheckResult(
        check_id=result.check_id,
        target=result.target,
        stage=result.stage,
        status="skip",
        started_at=result.started_at,
        finished_at=result.finished_at,
        summary=f"{_TRIAL_PREFIX}{result.summary}",
        payload={
            **result.payload,
            "on_trial": True,
            "would_return": result.status,
            "reason": ON_TRIAL,
        },
        metrics=result.metrics,
    )


def _failed(check: Check, t0: datetime, err: Exception, *, trial: bool) -> CheckResult:
    """Build the skip for a run that raised.

    It is built from nothing the run made, and without `on_trial`, since
    either may be what failed.
    """
    kind = type(err).__name__
    payload: dict[str, Any] = {
        "internal_error": kind,
        "on_trial": trial,
        "reason": ON_TRIAL if trial else UNDECIDED,
    }
    if trial:
        payload["would_return"] = "skip"
    return CheckResult(
        check_id=check.id,
        target=check.target,
        stage=check.stage,
        status="skip",
        started_at=t0,
        finished_at=utcnow(),
        summary=f"{_TRIAL_PREFIX if trial else ''}can't judge: internal error ({kind})",
        payload=payload,
    )


def make_watch(folders: Mapping[str, str], alerting: frozenset[str]) -> Watch | None:
    """Set up the shared watch.

    Fails open: a bad view file loses these checks and nothing else, and a
    name that is no radar here is logged and stays on trial.

    Args:
        folders: The radars this profile watches.
        alerting: The radars named in SENTINEL_NO_ECHO_ALERT_RADARS.

    Returns:
        The watch, or None when the view file can't be used.
    """
    try:
        views = load_views()
    except ViewsError:
        log.exception("echo checks not registered: the view file can't be used")
        return None
    radars = frozenset(views.radars) & frozenset(folders)
    if unknown := alerting - radars:
        log.error(
            "SENTINEL_NO_ECHO_ALERT_RADARS names %s, which has no echo check. Known: %s",
            ", ".join(sorted(unknown)),
            ", ".join(sorted(radars)),
        )
    return Watch(views, radars, alerting)


# Only where KMUX's frames can be read, which is an AQPI deployment with the
# mount. Without the second witness no radar could ever be judged.
WATCH: Final = (
    make_watch(RADAR_FOLDER, SETTINGS.no_echo_alert_radars)
    if _fs.available() and KMUX in NEXRAD_SITES
    else None
)
if WATCH is not None:
    _l4.FRAME_TAKERS.append(WATCH.take)
    for _radar in sorted(WATCH.radars):
        register(EchoCheck(_radar, WATCH))
    register(EchoFleetCheck(WATCH))
