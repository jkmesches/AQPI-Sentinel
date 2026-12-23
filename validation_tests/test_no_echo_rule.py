"""The two-witness rule, the learned views, and a replay of real history.

Run with pytest from the project root:

    python -m pytest validation_tests/test_no_echo_rule.py

The replay cases are the outages and false alarms the rule was built on, so a change that loses
one of them fails here. The healthy cases come from the period the views were learned from, so they
guard against a regression and are no independent test of the rule.
"""

from __future__ import annotations

import json
from datetime import timedelta

import numpy as np
import pytest
from no_echo_support import case, cells, every, first, none, open_view, rows, utc

from backend.no_echo import tracker
from backend.no_echo.geometry import CELLS, disc
from backend.no_echo.learn import LEAST_DRY, LEAST_WET, REACH_KM, Outage, learn_view, often
from backend.no_echo.rule import SPREAD, Reading, judge, own_echo, pick
from backend.no_echo.views import (
    View,
    ViewsError,
    dump_views,
    load_views,
    parse_views,
)

NOON = utc("2026-12-21 12:00")
TEN = timedelta(minutes=10)
VIEWS = load_views()


def rain(count: int) -> Reading:
    """Judge a blind radar with `count` agreed cells."""
    # KMUX fully covered, so the C-band alone sets the count.
    return judge(cells(), cells(rain=first(count)), cells(rain=every()), open_view())


# --- the rule -------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "verdict", "compare"),
    [
        (0, "unjudged", "unjudged"),
        (99, "unjudged", "unjudged"),
        (100, "unjudged", "silent"),
        (199, "unjudged", "silent"),
        (200, "silent", "silent"),
    ],
)
def test_it_takes_200_cells(count: int, verdict: str, compare: str) -> None:
    got = rain(count)
    assert (got.verdict, got.compare, got.cells) == (verdict, compare, count)


@pytest.mark.parametrize(("seen", "verdict"), [(0, "silent"), (49, "silent"), (50, "seeing")])
def test_under_5_percent_is_silent(seen: int, verdict: str) -> None:
    got = judge(cells(echo=first(seen)), cells(rain=first(1000)), cells(rain=every()), open_view())
    assert got.verdict == verdict
    assert got.share == pytest.approx(seen / 1000)


def test_both_witnesses_must_show_the_rain() -> None:
    wet, dry = cells(rain=rows(10)), cells()
    assert judge(cells(), wet, wet, open_view()).verdict == "silent"
    assert judge(cells(), wet, dry, open_view()).verdict == "unjudged"
    assert judge(cells(), dry, wet, open_view()).verdict == "unjudged"


def test_kmux_may_be_one_cell_off_and_no_more() -> None:
    north = np.roll(rows(5), 80 * 10)
    for shift, agreed in ((1, 4), (5, 1), (6, 0)):
        got = judge(cells(), cells(rain=np.roll(north, 80 * shift)), cells(rain=north), open_view())
        assert got.cells == pytest.approx(80 * (agreed + (shift == 1)), abs=0)


def test_ground_the_radar_never_sees_does_not_count() -> None:
    blocked = View(~rows(8), none(), 0.97)
    got = judge(cells(), cells(rain=rows(10)), cells(rain=every()), blocked)
    assert (got.verdict, got.cells) == ("unjudged", 160)


def test_own_echo_leaves_clutter_out() -> None:
    assert own_echo(cells(echo=first(300)), View(every(), first(100), 0.97)) == 200


# --- choosing the frames --------------------------------------------------


def test_the_newest_scan_with_a_close_set_is_used() -> None:
    """KMUX lags, so the newest X-band scan has no partner yet."""
    own = [NOON, NOON + 4 * SPREAD / 5, NOON + 3 * SPREAD]
    assert pick(own, [NOON, NOON + SPREAD], [NOON]) == (own[1], NOON, NOON)


@pytest.mark.parametrize(
    ("late", "found"), [(SPREAD, True), (SPREAD + timedelta(seconds=1), False)]
)
def test_scans_may_be_5_minutes_apart(late: timedelta, found: bool) -> None:
    assert (pick([NOON], [NOON], [NOON + late]) is not None) == found
    # The witnesses on either side of the radar's scan are too far from each other.
    assert (pick([NOON], [NOON - late / 2], [NOON + late / 2]) is not None) == found


def test_no_frames_make_no_set() -> None:
    assert pick([], [NOON], [NOON]) is None
    assert pick([NOON], [], [NOON]) is None
    assert pick([NOON], [NOON], []) is None


# --- the view file --------------------------------------------------------


def test_the_shipped_views_cover_the_five_radars() -> None:
    assert set(VIEWS.radars) == {"XEBY", "XSCR", "XSCV", "XSCW", "XSWR"}
    for name, view in VIEWS.radars.items():
        assert view.usual.sum() > 1000, name
        assert view.typical > 0.9, name
        assert not (view.usual & view.clutter).any(), name
        assert not (view.usual & ~disc(39)).any(), name


def test_the_shipped_positions_match_the_map() -> None:
    from backend.api.routes.radars import RADAR_META

    for name, site in VIEWS.sites.items():
        meta = RADAR_META[name]
        half = meta.get("frame_half_m", meta["range_m"])
        assert (site.lat, site.lon, site.half_m) == (meta["lat"], meta["lon"], half), name


def test_the_five_outages_were_left_out() -> None:
    left_out = VIEWS.about["left_out"]
    assert isinstance(left_out, list)
    assert sorted(str(o).split()[0] for o in left_out) == ["XEBY", "XEBY", "XEBY", "XSCR", "XSWR"]


def test_views_survive_a_round_trip() -> None:
    again = parse_views(dump_views(VIEWS))
    assert again.sites == VIEWS.sites
    for name, view in VIEWS.radars.items():
        assert (again.radars[name].usual == view.usual).all()
        assert (again.radars[name].clutter == view.clutter).all()


def broken(**changes: object) -> str:
    """The shipped file with some top-level parts replaced."""
    return json.dumps({**json.loads(dump_views(VIEWS)), **changes})


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        "null",
        "[" * 100_000,
        broken(version=2),
        broken(sites={}),
        broken(sites={"XSWR": [37.5]}),
        broken(sites={"XSWR": ["north", -122, 40000]}),
        broken(sites={"XSWR": [10**400, -122, 40000]}),
        broken(radars={"XSWR": {"typical": 0.9, "usual": "AAAA", "clutter": "AAAA"}}),
        broken(radars={"XSWR": {"typical": 0.9, "usual": "?", "clutter": "?"}}),
        broken(radars={"XSWR": {"typical": 0.9, "usual": 5, "clutter": 5}}),
        broken(radars={"XSWR": {"typical": 0}}),
        broken(radars={"XSWR": {"typical": float("nan")}}),
        broken(radars=[]),
    ],
)
def test_a_damaged_view_file_is_refused(text: str) -> None:
    with pytest.raises(ViewsError):
        parse_views(text)


def test_a_missing_view_file_is_refused(tmp_path: object) -> None:
    from pathlib import Path

    with pytest.raises(ViewsError, match="can't be read"):
        load_views(Path(str(tmp_path)) / "none.json")


# --- learning -------------------------------------------------------------


def test_ground_that_is_usually_missed_is_left_out() -> None:
    frames = 40
    wet = np.ones((frames, CELLS), bool)
    echo = np.zeros((frames, CELLS), bool)
    middle, south = disc(20), disc(39) & ~disc(20)
    echo[:, middle] = True
    echo[: frames // 2 - 1, south] = True
    view = learn_view(echo, wet, none(), none())
    assert (view.usual == middle).all()
    echo[: frames // 2, south] = True
    assert (learn_view(echo, wet, none(), none()).usual == disc(39)).all()


def test_ground_with_little_rain_is_left_out() -> None:
    wet = np.zeros((LEAST_WET, CELLS), bool)
    wet[:, disc(20)] = True
    wet[1:, disc(39)] = True
    view = learn_view(wet, wet, none(), none())
    assert (view.usual == disc(20)).all()


def test_clutter_is_left_out() -> None:
    wet = np.ones((20, CELLS), bool)
    view = learn_view(wet, wet, rows(40), np.roll(rows(5), 80 * 50))
    assert not (view.usual & rows(40)).any()
    assert not (view.usual & np.roll(rows(5), 80 * 50)).any()
    assert (view.clutter == rows(40)).all()
    assert view.typical == 1.0


def test_learning_refuses_too_little_history() -> None:
    few = np.zeros((LEAST_DRY - 1, CELLS), bool)
    with pytest.raises(ViewsError, match="dry frames"):
        often(few)
    with pytest.raises(ViewsError, match="enough rain"):
        learn_view(few, few, none(), none())
    with pytest.raises(ViewsError, match="match"):
        learn_view(few, few[1:], none(), none())


def test_just_enough_history_is_enough() -> None:
    assert not often(np.zeros((LEAST_DRY, CELLS), bool)).any()
    wet = np.zeros((LEAST_WET, CELLS), bool)
    inside = np.flatnonzero(disc(39))
    wet[:, inside[:200]] = True
    assert learn_view(wet, wet, none(), none()).usual.sum() == 200
    wet[:, inside[199]] = False
    with pytest.raises(ViewsError, match="enough rain"):
        learn_view(wet, wet, none(), none())


def test_the_limits_are_the_ones_agreed() -> None:
    assert timedelta(minutes=5) == SPREAD
    assert (LEAST_WET, LEAST_DRY, REACH_KM) == (10, 50, 39.0)


def test_clutter_is_what_dry_frames_often_paint() -> None:
    dry = np.zeros((100, CELLS), bool)
    dry[:5, 0] = True
    dry[:6, 1] = True
    assert np.flatnonzero(often(dry)).tolist() == [1]


def test_outages_need_zones_and_an_order() -> None:
    with pytest.raises(ValueError, match="zone"):
        Outage("XSWR", NOON.replace(tzinfo=None), NOON)
    with pytest.raises(ValueError, match="before"):
        Outage("XSWR", NOON, NOON)
    outage = Outage("XSWR", NOON, NOON + TEN)
    assert outage.covers("XSWR", NOON)
    assert outage.covers("XSWR", NOON + TEN)
    assert not outage.covers("XSWR", NOON + 2 * TEN)
    assert not outage.covers("XEBY", NOON)


# --- replay ---------------------------------------------------------------


def replay(name: str) -> tuple[list[Reading], tracker.State, list[tuple[str, str]]]:
    """Run a case through the rule and the tracker, with each alarm change and its time."""
    radar, moments = case(name)
    view, state = VIEWS.radars[radar], tracker.State()
    readings, changes = [], []
    for moment in moments:
        was = state.opened
        if moment.cband is not None and moment.kmux is not None:
            reading = judge(moment.own, moment.cband, moment.kmux, view)
            readings.append(reading)
            state = tracker.add_reading(state, moment.scan, reading.verdict, TEN)
        state = tracker.add_frame(state, moment.scan, own_echo(moment.own, view))
        if (state.opened is None) != (was is None):
            changes.append(("closed" if was else "opened", f"{moment.scan:%H:%M}"))
    return readings, state, changes


def test_the_december_outage_alarms_and_ends() -> None:
    readings, _, changes = replay("xswr_outage")
    assert changes == [("opened", "08:40"), ("closed", "19:10")]
    assert sum(r.verdict == "silent" for r in readings) == 52
    assert max(r.share or 0 for r in readings if r.verdict == "silent") < 0.01


def test_the_november_outage_alarms_and_ends() -> None:
    readings, _, changes = replay("xeby_outage")
    assert changes == [("opened", "13:30"), ("closed", "16:50")]
    assert sum(r.verdict == "silent" for r in readings) == 24


def test_stray_specks_are_not_echo() -> None:
    """A deaf radar painted specks in a tenth of its cells, which once read as 9 to 20%."""
    readings, _, changes = replay("xscr_specks")
    assert [r.verdict for r in readings].count("silent") == 3
    assert not any(r.verdict == "seeing" for r in readings)
    assert [r.compare for r in readings].count("silent") == 6
    assert changes == []


def test_false_rain_from_the_c_band_alone_is_not_judged() -> None:
    """In dry weather the C-band painted rain over a healthy radar for hours."""
    readings, _, changes = replay("false_rain")
    radar, moments = case("false_rain")
    # Without KMUX's word this is a silent radar, for over an hour of readings.
    alone = [
        judge(m.own, m.cband, cells(rain=every()), VIEWS.radars[radar]).verdict
        for m in moments
        if m.cband is not None
    ]
    assert alone.count("silent") >= 10
    assert {r.verdict for r in readings} == {"unjudged"}
    assert {r.compare for r in readings} == {"unjudged"}
    assert max(r.cells for r in readings) < 10
    assert changes == []


@pytest.mark.parametrize("name", ["xswr", "xeby", "xscr", "xscv", "xscw"])
def test_rain_the_views_were_learned_from_reads_as_seen(name: str) -> None:
    """A change to the rule or the views must not lose rain it once saw.

    These days are part of what `views.json` was learned from, so this says
    nothing about how the rule does on rain it has not met.
    """
    readings, state, changes = replay(f"rain_{name}")
    judged = [r for r in readings if r.verdict != "unjudged"]
    assert len(judged) >= 10
    assert min(r.share or 0 for r in judged) > 0.5
    assert changes == []
    assert state.silence == timedelta(0)
