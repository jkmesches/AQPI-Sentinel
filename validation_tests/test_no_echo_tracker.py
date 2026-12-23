"""When an alarm opens and closes, checked at the limits and over random traces.

Run with pytest from the project root:

    python -m pytest validation_tests/test_no_echo_tracker.py
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import timedelta
from typing import cast

import pytest
from no_echo_support import utc

from backend.no_echo import tracker
from backend.no_echo.report import SAY_CLOSED, Case, find, find_together
from backend.no_echo.rule import Reading, Verdict
from backend.no_echo.tracker import (
    OPEN_AFTER,
    OWN_CELLS,
    SHARED_WITHIN,
    SPACING,
    SPELL_GAP,
    State,
    add_frame,
    add_reading,
    dump_state,
    lasting,
    load_state,
    shared,
)

NOON = utc("2026-12-21 12:00")
MINUTE = timedelta(minutes=1)
# The first reading of a spell adds no silence, so an hour of it takes one more.
SILENT_RUNS = OPEN_AFTER // SPACING + 1


def silence(count: int, state: State = State(), start: int = 0) -> State:  # noqa: B008  a State is frozen
    """Add `count` silent readings, 5 minutes apart."""
    for i in range(count):
        state = add_reading(state, NOON + (start + i) * SPACING, "silent")
    return state


def alarmed() -> State:
    """A state whose alarm has just opened."""
    return silence(SILENT_RUNS)


AFTER = NOON + SILENT_RUNS * SPACING


# --- opening --------------------------------------------------------------


def test_an_hour_of_silence_opens_an_alarm() -> None:
    almost = silence(SILENT_RUNS - 1)
    assert almost.opened is None
    assert almost.silence == OPEN_AFTER - SPACING
    state = alarmed()
    assert state.opened == NOON + OPEN_AFTER
    assert state.began == NOON


def test_an_alarm_takes_an_hour_from_the_first_silent_scan_to_the_last() -> None:
    """Twelve readings 5 minutes apart span 55 minutes, which is not the hour agreed."""
    assert silence(12).opened is None
    assert silence(13).opened == NOON + timedelta(minutes=60)


def test_unjudged_readings_neither_count_nor_reset() -> None:
    state = silence(6)
    for i in range(6, 12):
        assert add_reading(state, NOON + i * SPACING, "unjudged") == state
    assert silence(6, state, start=12).opened is None
    assert silence(7, state, start=12).opened == NOON + 18 * SPACING


def test_time_that_was_not_judged_is_not_silence() -> None:
    """Two readings two hours apart stand for one step between runs, and not two hours."""
    state = add_reading(silence(1), NOON + SPELL_GAP, "silent")
    assert state.silence == SPACING


@pytest.mark.parametrize(("extra", "kept"), [(timedelta(0), True), (timedelta(seconds=1), False)])
def test_a_gap_over_two_hours_starts_again(extra: timedelta, kept: bool) -> None:
    late = NOON + 5 * SPACING + SPELL_GAP + extra
    state = add_reading(silence(6), late, "silent")
    assert (state.began == NOON) == kept
    assert state.silence == (6 * SPACING if kept else timedelta(0))


def test_an_open_alarm_keeps_its_start_through_a_gap() -> None:
    """The alarm's text and the group both go by the start of the spell that opened it."""
    late = NOON + timedelta(days=20)
    state = add_reading(alarmed(), late, "silent")
    assert (state.began, state.opened) == (NOON, alarmed().opened)
    assert (state.last_silent, state.silence) == (late, timedelta(0))
    other = replace(alarmed(), began=NOON + SPACING)
    assert shared({"XSWR": state, "XEBY": other}) == {"XSWR", "XEBY"}


def test_one_seeing_reading_starts_again() -> None:
    state = add_reading(silence(SILENT_RUNS - 1), AFTER, "seeing")
    assert (state.began, state.silence) == (None, timedelta(0))
    assert silence(SILENT_RUNS - 1, state, start=20).opened is None


def test_the_same_or_an_older_scan_counts_once() -> None:
    state = silence(3)
    assert add_reading(state, NOON + 2 * SPACING, "silent") == state
    assert add_reading(state, NOON, "seeing") == state


def test_close_readings_count_for_the_time_between_them() -> None:
    state = State()
    for i in range(13):
        state = add_reading(state, NOON + i * MINUTE, "silent")
    assert state.silence == 12 * MINUTE


# --- closing --------------------------------------------------------------


def test_two_seeing_readings_close_an_alarm() -> None:
    once = add_reading(alarmed(), AFTER, "seeing")
    assert once.opened is not None
    # Nothing judged in between, and it still counts as two in a row.
    once = add_reading(once, AFTER + SPACING, "unjudged")
    twice = add_reading(once, AFTER + 2 * SPACING, "seeing")
    assert (twice.opened, twice.closed) == (None, AFTER + 2 * SPACING)
    assert twice.silence == timedelta(0)


def test_one_scan_judged_twice_does_not_close_an_alarm() -> None:
    """The check can run twice before the next set of pictures arrives."""
    once = add_reading(alarmed(), AFTER, "seeing")
    assert add_reading(once, AFTER, "seeing") == once
    assert once.opened is not None


def test_a_silent_reading_between_keeps_it_open() -> None:
    state = alarmed()
    for i, verdict in enumerate(("seeing", "silent", "seeing", "silent")):
        state = add_reading(state, AFTER + i * SPACING, cast(Verdict, verdict))
    assert state.opened is not None
    assert state.began == NOON


@pytest.mark.parametrize(("cells", "closes"), [(OWN_CELLS - 1, False), (OWN_CELLS, True)])
def test_three_frames_of_its_own_echo_close_an_alarm(cells: int, closes: bool) -> None:
    state = alarmed()
    for i in range(3):
        assert state.opened is not None
        state = add_frame(state, AFTER + i * 2 * MINUTE, cells)
    assert (state.opened is None) == closes


def test_own_frames_must_follow_each_other() -> None:
    state = alarmed()
    for i, cells in enumerate((500, 500, 0, 500, 500)):
        state = add_frame(state, AFTER + i * MINUTE, cells)
    assert state.opened is not None
    assert add_frame(state, AFTER + 5 * MINUTE, 500).opened is None


def test_own_frames_from_before_the_last_silence_do_not_count() -> None:
    state = alarmed()
    last = state.last_silent
    assert last is not None
    for i in range(3, 0, -1):
        state = add_frame(state, last - i * MINUTE, 500)
    assert state.opened is not None
    assert add_frame(state, last, 500).own_run == 0
    # The same frame offered again adds nothing.
    once = add_frame(state, AFTER, 500)
    assert add_frame(once, AFTER, 500) == once


def test_a_closed_alarm_can_open_again() -> None:
    state = add_reading(add_reading(alarmed(), AFTER, "seeing"), AFTER + SPACING, "seeing")
    again = silence(SILENT_RUNS, state, start=20)
    assert again.opened is not None
    assert again.began == NOON + 20 * SPACING


# --- two radars -----------------------------------------------------------


@pytest.mark.parametrize(("extra", "both"), [(timedelta(0), True), (timedelta(seconds=1), False)])
def test_radars_silent_within_an_hour_are_together(extra: timedelta, both: bool) -> None:
    first = State(opened=AFTER, began=NOON, last_silent=AFTER)
    second = State(opened=AFTER, began=NOON + SHARED_WITHIN + extra, last_silent=AFTER)
    got = shared({"XSWR": first, "XEBY": second, "XSCR": State(), "XSCW": silence(3)})
    assert got == (frozenset({"XSWR", "XEBY"}) if both else frozenset())


def test_one_radar_is_not_together_with_itself() -> None:
    assert shared({"XSWR": alarmed()}) == frozenset()


@pytest.mark.parametrize(
    ("state", "after", "still"),
    [
        (alarmed(), timedelta(0), True),
        (alarmed(), SPELL_GAP, True),
        (alarmed(), SPELL_GAP + timedelta(seconds=1), False),
        (replace(alarmed(), silence=OPEN_AFTER - SPACING), timedelta(0), False),
        (replace(alarmed(), opened=None), timedelta(0), False),
        (State(), timedelta(0), False),
    ],
)
def test_an_alarm_lasts_while_its_spell_does(state: State, after: timedelta, still: bool) -> None:
    assert lasting(state, NOON + OPEN_AFTER + after) == still


# --- random traces --------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_invariants_hold_over_random_traces(seed: int) -> None:
    """What must hold after each step, whatever the order of events."""
    rng = random.Random(seed)
    state, now, judged = State(), NOON, []
    for _ in range(400):
        now += timedelta(seconds=rng.choice([0, 60, 120, 300, 300, 300, 1800, 7300]))
        was = state
        if rng.random() < 0.6:
            verdict: Verdict = rng.choices(["silent", "unjudged", "seeing"], [12, 3, 1])[0]  # type: ignore[assignment]  # choices loses the literal
            state = add_reading(state, now, verdict)
            if verdict == "unjudged":
                assert state == was
            elif was.judged is None or now > was.judged:
                judged.append((now, verdict))
        else:
            state = add_frame(state, now, rng.choice([0, 0, 199, 200, 900]))
            assert state.silence == was.silence or state.opened is None
        if state.began is not None and state.last_silent is not None:
            # Silence is never more than was watched.
            watched = state.last_silent - (state.began if state.opened is None else NOON)
            assert state.silence <= watched
        if state.opened is not None and was.opened is None:
            assert state.silence >= OPEN_AFTER
            assert state.began is not None
            assert state.opened - state.began >= OPEN_AFTER
            silent = 0
            for _, kind in reversed(judged):
                if kind != "silent":
                    break
                silent += 1
            assert silent >= SILENT_RUNS
        if was.opened is not None and state.opened is None:
            assert state.closed == now
        assert load_state(json.loads(json.dumps(dump_state(state)))) == state


# --- storing --------------------------------------------------------------


GOOD = dump_state(alarmed())


@pytest.mark.parametrize(
    "stored",
    [
        None,
        5,
        [],
        "text",
        {},
        {**GOOD, "judged": "yesterday"},
        {**GOOD, "judged": "2026-12-21T12:00:00"},
        {**GOOD, "judged": 12},
        {**GOOD, "silence": -1},
        {**GOOD, "silence": float("nan")},
        {**GOOD, "silence": float("inf")},
        {**GOOD, "silence": 1e300},
        {**GOOD, "seeing_run": -1},
        {**GOOD, "own_run": True},
        {**GOOD, "own_run": 1.5},
        {**GOOD, "began": None},
        {**GOOD, "began": None, "last_silent": None},
    ],
)
def test_a_damaged_state_is_refused(stored: object) -> None:
    with pytest.raises(ValueError, match="stored state"):
        load_state(stored)


# --- what it says ---------------------------------------------------------


def reading(verdict: Verdict, share: float | None, cells: int = 400) -> Reading:
    return Reading(verdict, cells, share, verdict, cells, cells)


SILENT, SEEING = reading("silent", 0.01), reading("seeing", 0.95)
UNJUDGED = reading("unjudged", 0.0, 12)


def say(
    state: State, got: Reading | None, *, why: str = "", together: frozenset[str] = frozenset()
) -> tuple[str, str]:
    """The status and summary for XSWR."""
    found = find(Case("XSWR", state, got, why, together, 0.97, AFTER))
    return found.status, found.summary


def test_the_reading_that_opens_an_alarm_does_not_warn_yet() -> None:
    """The other radars of a shared fault get one run to reach the hour too."""
    assert say(alarmed(), SILENT) == ("skip", "no echo for an hour, waiting for one more reading")


def test_an_old_alarm_takes_a_new_hour_to_warn() -> None:
    """Weeks after a storm, one blank frame in rain is one reading and no alarm."""
    days = 20 * timedelta(days=1)
    state = add_reading(alarmed(), NOON + days, "silent")
    assert say(state, SILENT) == ("skip", "no echo again, 0 of 60 minutes")
    for i in range(1, SILENT_RUNS):
        assert say(state, SILENT)[0] == "skip"
        state = add_reading(state, NOON + days + i * SPACING, "silent")
    assert say(state, SILENT)[0] == "warn"


def test_only_a_confirmed_open_alarm_warns() -> None:
    status, text = say(silence(SILENT_RUNS + 1), SILENT)
    assert status == "warn"
    assert "XSWR shows no echo while it is raining over it since 2026-12-21 12:00Z." in text
    assert "1% of the area" in text
    assert "(normally 97%)" in text


@pytest.mark.parametrize(
    ("got", "why", "part"),
    [
        (
            UNJUDGED,
            "",
            "waiting for rain to confirm (12 km² of rain in its view, and it takes 200)",
        ),
        (None, "its files are not arriving", "waiting for rain to confirm (its files"),
        (SEEING, "", "waiting for a second"),
    ],
)
def test_an_open_alarm_waits_without_closing(got: Reading | None, why: str, part: str) -> None:
    status, text = say(alarmed(), got, why=why)
    assert status == "skip"
    assert part in text


def test_silent_together_leaves_the_alarm_to_the_group() -> None:
    both = frozenset({"XSWR", "XEBY"})
    assert say(alarmed(), SILENT, together=both) == ("skip", "no echo, silent together with XEBY")
    found = find_together(both, lasting=True)
    assert found.status == "warn"
    assert "XEBY and XSWR stopped showing echo within an hour" in found.summary
    waiting = find_together(both, lasting=False)
    assert waiting.status == "skip"
    assert "XEBY and XSWR fell silent together, waiting for rain" in waiting.summary
    assert find_together(frozenset(), lasting=False).status == "pass"


def test_silence_short_of_an_hour_is_no_verdict() -> None:
    assert say(silence(7), SILENT) == ("skip", "no echo in 400 km² of rain, 30 of 60 minutes")


def test_a_radar_that_sees_rain_passes() -> None:
    assert say(State(), SEEING) == ("pass", "sees 95% of 400 km² of rain in its view")


def test_a_recent_end_is_said_once_more_and_not_for_long() -> None:
    assert say(State(closed=AFTER - SAY_CLOSED), None)[0] == "pass"
    assert say(State(closed=AFTER - SAY_CLOSED - MINUTE), None, why="no rain") == (
        "skip",
        "can't judge: no rain",
    )
    assert say(State(), None) == ("skip", "can't judge: no set of pictures")


def test_the_limits_are_the_ones_agreed() -> None:
    """docs/09-radar-no-echo.md states these, and the other tests use them by name."""
    assert timedelta(minutes=60) == OPEN_AFTER
    assert timedelta(minutes=5) == SPACING
    assert timedelta(hours=2) == SPELL_GAP
    assert timedelta(hours=1) == SHARED_WITHIN
    assert timedelta(hours=1) == SAY_CLOSED
    assert (tracker.SEEING_TO_CLOSE, tracker.OWN_FRAMES_TO_CLOSE, OWN_CELLS) == (2, 3, 200)
