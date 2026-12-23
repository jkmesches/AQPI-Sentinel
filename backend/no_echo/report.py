"""Say what a radar's state and reading amount to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, TypeAlias

from .rule import LEAST_CELLS, Reading
from .tracker import OPEN_AFTER, State

Status: TypeAlias = Literal["pass", "warn", "skip"]

# How long after an alarm closed the check still says so, in case the first
# run that did was lost to a restart.
SAY_CLOSED: Final = timedelta(hours=1)


@dataclass(frozen=True)
class Case:
    """What is known about one radar after a run.

    Attributes:
        radar: The radar's id.
        state: Its state, with this run counted.
        reading: This run's reading, or None when no set of frames was found.
        why: Why no set was found, or an empty string.
        together: The radars that fell silent together.
        typical: The share of rain it normally sees, 0 to 1.
        now: The time now.
    """

    radar: str
    state: State
    reading: Reading | None
    why: str
    together: frozenset[str]
    typical: float
    now: datetime

    @property
    def undecided(self) -> str | None:
        """Why this run can't judge the radar, or None when it did."""
        if self.reading is None:
            return self.why or "no set of pictures"
        if self.reading.verdict == "unjudged":
            return f"{self.reading.cells} km² of rain in its view, and it takes {LEAST_CELLS}"
        return None


@dataclass(frozen=True)
class Finding:
    """What a run found, whether or not the check may say so.

    A skip here is never a sign of health, so it must not close an alarm.

    Attributes:
        status: The status.
        summary: The line for people.
    """

    status: Status
    summary: str


def _alarm_text(case: Case) -> str:
    """The alarm's text, which says what was seen and names no cause."""
    since = "" if case.state.began is None else f" since {case.state.began:%Y-%m-%d %H:%M}Z"
    seen = ""
    if case.reading is not None and case.reading.share is not None:
        seen = (
            f" Its pictures show echo in {case.reading.share:.0%} of the area where the C-band and "
            f"KMUX both see rain (normally {case.typical:.0%})."
        )
    return (
        f"{case.radar} shows no echo while it is raining over it{since}.{seen} Files are still "
        "arriving on time. Check the radar's transmitter and receiver, then its processing."
    )


def _so_far(state: State) -> str:
    """How much of the hour a spell has reached."""
    so_far, needed = (round(t.total_seconds() / 60) for t in (state.silence, OPEN_AFTER))
    return f"{so_far} of {needed} minutes"


def _with_alarm(case: Case) -> Finding:
    """The finding while an alarm is open."""
    if case.radar in case.together:
        others = ", ".join(sorted(case.together - {case.radar}))
        return Finding("skip", f"no echo, silent together with {others}")
    if case.undecided is not None:
        return Finding("skip", f"no echo, waiting for rain to confirm ({case.undecided})")
    if case.reading is not None and case.reading.verdict == "seeing":
        return Finding("skip", "echo is back in one reading, waiting for a second")
    state = case.state
    if state.silence < OPEN_AFTER:
        return Finding("skip", f"no echo again, {_so_far(state)}")
    if state.last_silent == state.opened:
        # A radar that fell silent with this one may reach the hour a few
        # minutes later, and the two then belong in one alarm.
        return Finding("skip", "no echo for an hour, waiting for one more reading")
    return Finding("warn", _alarm_text(case))


def find(case: Case) -> Finding:
    """Decide what to report for a radar.

    Args:
        case: What is known about it.

    Returns:
        A warning for an open alarm confirmed by this run, a pass for a radar
        that sees the rain or has just come back, and a skip otherwise.
    """
    if case.state.opened is not None:
        return _with_alarm(case)
    reading, closed = case.reading, case.state.closed
    if case.undecided is not None or reading is None:
        if closed is not None and case.now - closed <= SAY_CLOSED:
            return Finding("pass", f"echo is back since {closed:%H:%M}Z")
        return Finding("skip", f"can't judge: {case.undecided}")
    if reading.verdict == "silent":
        return Finding("skip", f"no echo in {reading.cells} km² of rain, {_so_far(case.state)}")
    return Finding(
        "pass", f"sees {reading.share or 0:.0%} of {reading.cells} km² of rain in its view"
    )


def find_together(together: frozenset[str], *, lasting: bool) -> Finding:
    """Decide what to report for the radars as a group.

    Args:
        together: The radars that fell silent within an hour of another.
        lasting: Whether at least two of them are still silent in rain.

    Returns:
        A warning that points at what they share, a skip while there is no
        rain to confirm it, or a pass with no such radars.
    """
    if not together:
        return Finding("pass", "no two radars silent together")
    names = " and ".join(sorted(together))
    if not lasting:
        return Finding("skip", f"{names} fell silent together, waiting for rain to confirm")
    return Finding(
        "warn",
        f"{names} stopped showing echo within an hour of each other, "
        "while it rains over them. Check the processing and plotting they share before the radars.",
    )
