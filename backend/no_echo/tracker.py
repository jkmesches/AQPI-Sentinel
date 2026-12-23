"""Turn a radar's readings into an alarm that opens and closes.

Times are scan times, never the wall clock, so a late or repeated run of a
check can't add silence that was not observed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Final

from .rule import Verdict

# Silence that opens an alarm (Joseph, 2026-12-22).
OPEN_AFTER: Final = timedelta(minutes=60)
# How much silence one reading can stand for, the time between two runs of a
# check. A longer wait between readings was not observed, so it isn't counted.
SPACING: Final = timedelta(minutes=5)
# Silent readings further apart than this belong to different spells.
SPELL_GAP: Final = timedelta(hours=2)
SEEING_TO_CLOSE: Final = 2
# The radar's own echo closes an alarm too, since the rain is often over when
# a radar comes back.
OWN_FRAMES_TO_CLOSE: Final = 3
OWN_CELLS: Final = 200
# Radars that fall silent this close together point at shared processing.
SHARED_WITHIN: Final = timedelta(hours=1)


@dataclass(frozen=True)
class State:
    """Where one radar stands.

    Attributes:
        judged: Scan of the last silent or seeing reading.
        framed: Scan of the last of the radar's own frames counted.
        began: First scan of the current silent spell.
        last_silent: Last silent scan of that spell.
        silence: How much silence the current spell has added up. With an alarm
            open, this can be a later spell than the one `began` belongs to.
        seeing_run: Seeing readings in a row.
        own_run: Frames in a row with echo of the radar's own.
        opened: Scan that opened the alarm, or None with no alarm open.
        closed: Scan that closed the last alarm, or None.
    """

    judged: datetime | None = None
    framed: datetime | None = None
    began: datetime | None = None
    last_silent: datetime | None = None
    silence: timedelta = timedelta(0)
    seeing_run: int = 0
    own_run: int = 0
    opened: datetime | None = None
    closed: datetime | None = None


def _close(state: State, scan: datetime) -> State:
    """End the alarm and its spell."""
    return replace(
        state, opened=None, closed=scan, began=None, last_silent=None, silence=timedelta(0)
    )


def _silent(state: State, scan: datetime, spacing: timedelta) -> State:
    """Add one silent reading.

    The first of a spell adds nothing, so an hour of silence also spans an
    hour from the first silent scan to the last.
    """
    began, silence = state.began, state.silence
    if state.last_silent is None or scan - state.last_silent > SPELL_GAP:
        began, silence = scan, timedelta(0)
    else:
        silence += min(scan - state.last_silent, spacing)
    # An open alarm keeps the start of the spell that opened it.
    if state.opened is not None:
        began = state.began
    opened = state.opened
    if opened is None and silence >= OPEN_AFTER:
        opened = scan
    return replace(
        state,
        judged=scan,
        began=began,
        last_silent=scan,
        silence=silence,
        seeing_run=0,
        own_run=0,
        opened=opened,
    )


def add_reading(
    state: State, scan: datetime, verdict: Verdict, spacing: timedelta = SPACING
) -> State:
    """Count one reading.

    An unjudged reading changes nothing, and neither does a scan that is not
    newer than the last one judged.

    Args:
        state: The radar's state.
        scan: The radar's scan time.
        verdict: What the reading said.
        spacing: The most silence one reading stands for.

    Returns:
        The new state.
    """
    if verdict == "unjudged" or (state.judged is not None and scan <= state.judged):
        return state
    if verdict == "silent":
        return _silent(state, scan, spacing)
    seen = replace(state, judged=scan, seeing_run=state.seeing_run + 1)
    if state.opened is None:
        return replace(seen, began=None, last_silent=None, silence=timedelta(0))
    return _close(seen, scan) if seen.seeing_run >= SEEING_TO_CLOSE else seen


def add_frame(state: State, scan: datetime, echo_cells: int) -> State:
    """Count one of the radar's own frames, which can only close an alarm.

    A frame no newer than the last silent reading does not count.

    Args:
        state: The radar's state.
        scan: The frame's scan time.
        echo_cells: Cells with echo outside the radar's clutter.

    Returns:
        The new state.
    """
    if state.framed is not None and scan <= state.framed:
        return state
    fresh = state.last_silent is None or scan > state.last_silent
    run = state.own_run + 1 if fresh and echo_cells >= OWN_CELLS else 0
    counted = replace(state, framed=scan, own_run=run)
    if state.opened is not None and run >= OWN_FRAMES_TO_CLOSE:
        return _close(counted, scan)
    return counted


def lasting(state: State, now: datetime) -> bool:
    """Tell whether an open alarm's silence is still going on.

    An alarm stays open through dry weather, for weeks if need be, and until
    the rain is back nothing shows that the radar is still blind.

    Args:
        state: The radar's state.
        now: The time now.

    Returns:
        True when the current spell has lasted OPEN_AFTER and had a silent
        reading within SPELL_GAP.
    """
    return (
        state.opened is not None
        and state.last_silent is not None
        and state.silence >= OPEN_AFTER
        and now - state.last_silent <= SPELL_GAP
    )


def shared(states: Mapping[str, State]) -> frozenset[str]:
    """Find the radars that fell silent within an hour of another.

    Args:
        states: The state of each radar, by id.

    Returns:
        The ids, counting only radars with an open alarm.
    """
    began = {
        radar: state.began
        for radar, state in states.items()
        if state.opened is not None and state.began is not None
    }
    return frozenset(
        radar
        for radar, start in began.items()
        if any(o != radar and abs(other - start) <= SHARED_WITHIN for o, other in began.items())
    )


def dump_state(state: State) -> dict[str, str | int | float | None]:
    """Write a state as plain JSON values.

    Args:
        state: The state.

    Returns:
        One entry per field, with times in ISO form and silence in seconds.
    """
    out: dict[str, str | int | float | None] = {}
    for field in fields(state):
        value = getattr(state, field.name)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif isinstance(value, timedelta):
            value = value.total_seconds()
        out[field.name] = value
    return out


def _time(value: object) -> datetime | None:
    """Read a stored time, which must carry a zone."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"not a time: {value!r}")
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError(f"time without a zone: {value!r}")
    return when


def _duration(value: object) -> timedelta:
    """Read a stored duration in seconds."""
    if not isinstance(value, int | float) or not 0 <= value < float("inf"):
        raise TypeError(f"not a duration: {value!r}")
    return timedelta(seconds=value)


def _count(value: object) -> int:
    """Read a stored count."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise TypeError(f"not a count: {value!r}")
    return value


def load_state(stored: object) -> State:
    """Read what `dump_state` wrote.

    Args:
        stored: The stored value, from the database.

    Returns:
        The state.

    Raises:
        ValueError: If any part is missing, malformed or contradicts another.
    """
    if not isinstance(stored, Mapping):
        raise ValueError("a stored state is not a mapping")  # noqa: TRY004  one error for callers
    try:
        times = {
            name: _time(stored[name])
            for name in ("judged", "framed", "began", "last_silent", "opened", "closed")
        }
        state = State(
            **times,
            silence=_duration(stored["silence"]),
            seeing_run=_count(stored["seeing_run"]),
            own_run=_count(stored["own_run"]),
        )
    except (KeyError, TypeError, OverflowError, ValueError) as err:
        raise ValueError(f"stored state is malformed: {err}") from err
    if (state.began is None) != (state.last_silent is None) or (
        state.opened is not None and state.began is None
    ):
        raise ValueError("stored state contradicts itself")
    return state
