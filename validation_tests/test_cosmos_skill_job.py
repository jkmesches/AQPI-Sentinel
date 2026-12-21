"""Scoring one day: agreement with `cosmos-skill`, the day boundary, and every failure path.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_job.py

The station files and NOAA replies are the real ones from `cosmos-skill`'s cache (cut down to the
CO-OPS stations), served from disk and through an httpx mock transport. The comparison with
`cosmos-skill` runs the whole path from K2 listing to scores, with a child process per file. The
other tests read the files in this process, and `test_cosmos_skill_k2.py` covers the child.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from cosmos_skill_support import (
    GAUGES,
    HIS_FIXTURES,
    TOLERANCE_M,
    FakeNoaa,
    FolderFiles,
    copy_day,
    expected,
    make_client,
    make_k2,
    max_difference_m,
    utc,
    write_his,
)

from backend.cosmos_skill.job import (
    DayResult,
    DayState,
    Schedule,
    days_to_run,
    result_rank,
    score_day,
)

SCHEDULE = Schedule(hour_utc=22, lookback_days=3, max_attempts=3, retry_gap_s=7200.0)


def run_day(
    day: date, root: Path, cache: Path, noaa: FakeNoaa, gauges: tuple[str, ...] = GAUGES
) -> DayResult:
    return asyncio.run(score_day(day, FolderFiles(root), make_client(noaa, cache), gauges))


# --- agreement with cosmos-skill -----------------------------------------------------------


@pytest.mark.parametrize("day", ["20261122", "20261128"])
def test_the_scores_match_cosmos_skill_within_one_millimeter(day: str, tmp_path: Path) -> None:
    when = date(int(day[:4]), int(day[4:6]), int(day[6:]))
    client = make_client(FakeNoaa(), tmp_path)
    result = asyncio.run(score_day(when, make_k2(HIS_FIXTURES), client, GAUGES))
    assert result.status == "ok"
    assert result.reason is None
    assert [g.status for g in result.gauges] == ["ok"] * 7
    assert max_difference_m(result, expected()[day]) < TOLERANCE_M


def test_the_scores_in_the_fixture_are_not_trivially_close() -> None:
    # A guard on the fixtures: the model reads about 30 cm low at these gauges, so a result
    # of zeros, or of the tide prediction's own numbers, would fail the 1 mm comparison.
    model = expected()["20261128"]["overall"]["model"]
    assert -0.4 < model["bias"] < -0.2
    assert model["rmse"] > 0.25


def test_each_gauge_carries_noaas_station_name(tmp_path: Path) -> None:
    result = run_day(date(2026, 11, 22), HIS_FIXTURES, tmp_path, FakeNoaa())
    assert result.gauges[0].station == "9414290"
    assert result.gauges[0].station_name == "San Francisco"


def test_a_rerun_of_the_day_sends_no_request_and_gives_the_same_result(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    first = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa)
    assert len(noaa.requests) == 14  # two products at each of seven gauges
    again = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa)
    assert len(noaa.requests) == 14
    assert again == first


# --- gauges without NAVD88 data, and CO-OPS errors ----------------------------------------


def test_a_gauge_with_no_navd88_datum_has_no_score_and_the_day_is_partial(
    tmp_path: Path,
) -> None:
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, FakeNoaa(), (*GAUGES, "9414458"))
    bare = result.gauges[-1]
    assert (bare.station, bare.status, bare.scores) == ("9414458", "no_navd88", None)
    assert bare.reason is not None
    assert "Datum" in bare.reason
    assert result.status == "partial"  # the configured gauges are chosen for having NAVD88
    assert result.reason == "9414458 no_navd88"
    assert max_difference_m(result, expected()["20261128"]) < TOLERANCE_M


def test_a_predictions_gap_that_mentions_the_datum_is_no_data_not_a_missing_datum(
    tmp_path: Path,
) -> None:
    # NOAA's predictions error says "make sure the Datum input is valid" for any gap.
    message = (
        b'{"error": {"message":"No Predictions data was found. Make sure the Datum is valid."}}'
    )
    noaa = FakeNoaa(script=[None, (400, message)])
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa, ("9414290",))
    assert result.gauges[0].status == "no_data"
    assert result.status == "failed"
    again = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa, ("9414290",))
    assert again.gauges[0].status == "ok"  # the gap was not cached as a lasting condition
    assert again.gauges[0].scores is not None
    want = expected()["20261128"]["gauges"]["9414290"]
    assert again.gauges[0].scores.n == want["n"]
    assert abs(again.gauges[0].scores.model.bias - want["model"]["bias"]) < TOLERANCE_M


def test_a_day_with_fewer_cycles_than_the_floor_is_partial_but_still_scored(
    tmp_path: Path,
) -> None:
    day = date(2026, 11, 28)
    files, noaa = FolderFiles(HIS_FIXTURES), make_client(FakeNoaa(), tmp_path)
    short = asyncio.run(score_day(day, files, noaa, GAUGES, min_cycles=24))
    assert short.status == "partial"
    assert short.reason == "only 23 cycles read, expected at least 24"
    assert short.overall is not None
    enough = asyncio.run(score_day(day, files, noaa, GAUGES, min_cycles=23))
    assert enough.status == "ok"


def test_a_gauge_with_no_data_makes_the_day_partial_with_no_score_for_it(tmp_path: Path) -> None:
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, FakeNoaa(), (*GAUGES, "9414688"))
    assert result.gauges[-1].status == "no_data"
    assert result.gauges[-1].scores is None
    assert result.status == "partial"
    assert result.reason is not None
    assert "9414688 no_data" in result.reason


@pytest.mark.parametrize(("observed", "status"), [(14, "partial"), (15, "ok")])
def test_a_gauge_under_half_its_observations_is_partial_and_asked_for_again(
    tmp_path: Path, observed: int, status: str
) -> None:
    root = tmp_path / "his"
    write_his(
        root / "2026" / "1123" / "forecast_20261123_0000_his.nc",
        [360.0 * k for k in range(30)],
        np.ones((30, 1)),
        ["coops_9414290"],
    )
    start = utc(2026, 11, 23)
    short = coops_body(start, observed, lambda _w: 0.0)
    full = coops_body(start, 30, lambda _w: 0.0)
    noaa = FakeNoaa(script=[(200, short), (200, full), (200, full), (200, full)])
    day = date(2026, 11, 23)
    first = run_day(day, root, tmp_path / "cache", noaa, ("9414290",))
    assert first.status == status
    assert first.overall is not None
    assert first.overall.n == observed
    if status == "partial":
        assert first.reason == "9414290 only 14 of 30 forecast values had observations"
        assert first.gauges[0].reason == "only 14 of 30 forecast values had observations"
    again = run_day(day, root, tmp_path / "cache", noaa, ("9414290",))
    assert (again.status, len(noaa.requests)) == ("ok", 4 if status == "partial" else 2)


def test_an_empty_reply_is_no_data_with_a_reason_of_its_own(tmp_path: Path) -> None:
    noaa = FakeNoaa(script=[(200, b'{"data": []}'), (200, b'{"predictions": []}')])
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa, ("9414290",))
    assert result.gauges[0].status == "no_data"
    assert result.gauges[0].reason == "NOAA sent no values"


def test_a_gauge_that_is_not_in_the_station_files_has_no_pairs(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa, ("9414290", "9414458"))
    assert result.gauges[1].status == "no_navd88"  # NOAA's answer is read first
    empty_files = tmp_path / "files"
    write_his(
        empty_files / "2026" / "1128" / "forecast_20261128_0100_his.nc",
        [3600.0, 4200.0],
        np.ones((2, 1)),
        ["coops_1111111"],
        epoch="2026-11-28 00:00:00 +00:00",
    )
    other = run_day(date(2026, 11, 28), empty_files, tmp_path, noaa, ("9414290",))
    assert other.gauges[0].status == "no_pairs"
    assert other.gauges[0].scores is None
    assert other.status == "failed"
    assert other.overall is None


def test_co_ops_down_fails_every_gauge_and_the_day_without_any_score(tmp_path: Path) -> None:
    noaa = FakeNoaa(script=[503] * 100)
    result = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa)
    assert result.status == "failed"
    assert [g.status for g in result.gauges] == ["failed"] * 7
    assert all(g.scores is None for g in result.gauges)
    assert result.overall is None
    assert all(band.scores is None for band in result.by_lead)
    assert len(noaa.requests) == 7 * 3  # the first request of each gauge, three attempts each


def test_one_failing_gauge_makes_the_day_partial_and_a_later_run_completes_it(
    tmp_path: Path,
) -> None:
    noaa = FakeNoaa(script=[503, 503, 503])
    first = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa)
    assert first.status == "partial"
    assert first.gauges[0].status == "failed"
    assert first.gauges[0].scores is None
    assert [g.status for g in first.gauges[1:]] == ["ok"] * 6
    assert first.overall is not None
    sent = len(noaa.requests)
    second = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, noaa)
    assert second.status == "ok"
    assert len(noaa.requests) - sent == 2  # only the failed gauge asks again
    assert max_difference_m(second, expected()["20261128"]) < TOLERANCE_M


# --- station files: missing and truncated -------------------------------------------------


def test_a_day_without_a_folder_is_missing(tmp_path: Path) -> None:
    result = run_day(date(2026, 11, 30), HIS_FIXTURES, tmp_path, FakeNoaa())
    assert (result.status, result.cycles, result.overall) == ("missing", 0, None)
    assert result.reason is not None
    assert "2026-11-30" in result.reason


def test_an_empty_day_folder_is_missing(tmp_path: Path) -> None:
    (tmp_path / "his" / "2026" / "1130").mkdir(parents=True)
    result = run_day(date(2026, 11, 30), tmp_path / "his", tmp_path / "cache", FakeNoaa())
    assert result.status == "missing"


def test_an_archive_root_that_is_not_mounted_fails_the_day(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    result = run_day(date(2026, 11, 28), tmp_path / "no-such-mount", tmp_path, noaa)
    assert result.status == "failed"
    assert result.reason == (
        "station files unavailable: the station-file archive is not mounted"  # and no path
    )
    assert noaa.requests == []


def test_files_of_another_cycle_date_in_the_folder_are_not_scored(tmp_path: Path) -> None:
    root = tmp_path / "his"
    folder = copy_day("1128", root)
    _ = (folder / "forecast_20261129_0000_his.nc").write_bytes(b"a cycle of the next day")
    _ = (folder / "forecast_20261128_0100_his.nc.part").write_bytes(b"half copied")
    _ = (folder / "notes.txt").write_text("x")
    result = run_day(date(2026, 11, 28), root, tmp_path / "cache", FakeNoaa())
    assert result.status == "ok"
    assert result.cycles == 23
    assert result.cycles_unreadable == 0


def test_a_truncated_station_file_is_set_aside_and_the_day_is_partial(tmp_path: Path) -> None:
    root = tmp_path / "his"
    folder = copy_day("1128", root)
    cut = folder / "forecast_20261128_1200_his.nc"
    cut.write_bytes(cut.read_bytes()[: cut.stat().st_size // 2])
    result = run_day(date(2026, 11, 28), root, tmp_path / "cache", FakeNoaa())
    assert result.status == "partial"
    assert (result.cycles, result.cycles_unreadable) == (22, 1)
    assert result.reason is not None
    assert "20261128_1200" in result.reason
    want = expected()["20261128"]["overall"]["n"]
    assert result.overall is not None
    assert 0 < result.overall.n < want  # the cut file's pairs are left out, none are invented


def test_a_day_whose_files_are_all_unreadable_fails(tmp_path: Path) -> None:
    root = tmp_path / "his"
    folder = copy_day("1122", root)
    for path in folder.glob("*.nc"):
        _ = path.write_bytes(b"")
    noaa = FakeNoaa()
    result = run_day(date(2026, 11, 22), root, tmp_path / "cache", noaa)
    assert (result.status, result.cycles, result.cycles_unreadable) == ("failed", 0, 2)
    assert noaa.requests == []


# --- the day boundary ---------------------------------------------------------------------


def coops_body(start: datetime, count: int, value_of: Any) -> bytes:
    rows = [
        {
            "t": (start + timedelta(minutes=6 * i)).strftime("%Y-%m-%d %H:%M"),
            "v": str(value_of(start + timedelta(minutes=6 * i))),
        }
        for i in range(count)
    ]
    return json.dumps(
        {"metadata": {"name": "Test Gauge"}, "data": rows, "predictions": rows}
    ).encode()


def test_cycles_and_observations_around_midnight_are_scored_in_the_cycles_own_day(
    tmp_path: Path,
) -> None:
    # The 23:00Z cycle of 11-23 steps every 6 minutes for 30 steps, to 01:54Z on 11-24. The
    # forecast reads 2.0. NOAA's observed level is 0.0 before midnight and 1.0 from it, and its
    # prediction is 0.5 throughout, so the 10 steps before midnight have an error of 2.0 and the
    # 20 after have 1.0.
    root = tmp_path / "his"
    write_his(
        root / "2026" / "1123" / "forecast_20261123_2300_his.nc",
        [82800.0 + 360.0 * k for k in range(30)],
        np.full((30, 1), 2.0),
        ["coops_9414290"],
    )
    # The cycle that starts at midnight belongs to the next day, and so does its folder.
    write_his(
        root / "2026" / "1124" / "forecast_20261124_0000_his.nc",
        [86400.0 + 360.0 * k for k in range(30)],
        np.full((30, 1), 9.0),
        ["coops_9414290"],
    )
    midnight = utc(2026, 11, 24)

    def observed(when: datetime) -> float:
        return 0.0 if when < midnight else 1.0

    body = coops_body(utc(2026, 11, 23, 22), 60, observed)
    body_p = coops_body(utc(2026, 11, 23, 22), 60, lambda _w: 0.5)
    noaa = FakeNoaa(script=[(200, body), (200, body_p)])
    result = run_day(date(2026, 11, 23), root, tmp_path / "cache", noaa, ("9414290",))
    assert result.status == "ok"
    assert result.cycles == 1
    assert (noaa.requests[0]["begin_date"], noaa.requests[0]["end_date"]) == (
        "20261123",
        "20261124",
    )
    assert result.overall is not None
    assert result.overall.n == 30
    assert result.overall.model.bias == pytest.approx((10 * 2.0 + 20 * 1.0) / 30)
    assert result.overall.tide.bias == pytest.approx((10 * 0.5 + 20 * -0.5) / 30)
    # Leads run 0 to 2.9 h, all in the first band.
    assert result.by_lead[0].scores is not None
    assert result.by_lead[0].scores.n == 30
    assert all(b.scores is None for b in result.by_lead[1:])
    # The next day scores the midnight cycle on its own.
    noaa_2 = FakeNoaa(script=[(200, coops_body(utc(2026, 11, 23, 22), 80, lambda _w: 0.0))] * 2)
    next_day = run_day(date(2026, 11, 24), root, tmp_path / "cache2", noaa_2, ("9414290",))
    assert next_day.cycles == 1
    assert next_day.overall is not None
    assert next_day.overall.model.bias == pytest.approx(9.0)


def test_nan_and_fill_forecast_values_and_non_finite_observations_make_no_pairs(
    tmp_path: Path,
) -> None:
    root = tmp_path / "his"
    level = np.full((10, 1), 1.0)
    level[1, 0] = np.nan
    level[2, 0] = -999.0  # the file's own fill value
    level[3, 0] = 1e30
    write_his(
        root / "2026" / "1123" / "forecast_20261123_0000_his.nc",
        [360.0 * k for k in range(10)],
        level,
        ["coops_9414290"],
    )
    start = utc(2026, 11, 23)
    rows = [
        {"t": (start + timedelta(minutes=6 * k)).strftime("%Y-%m-%d %H:%M"), "v": "0.0"}
        for k in range(10)
    ]
    rows[5]["v"] = "NaN"
    rows[6]["v"] = ""
    rows[7]["v"] = "-999"
    obs = json.dumps({"data": rows}).encode()
    pred = json.dumps({"predictions": rows[:5] + rows[8:]}).encode()
    noaa = FakeNoaa(script=[(200, obs), (200, pred)])
    result = run_day(date(2026, 11, 23), root, tmp_path / "cache", noaa, ("9414290",))
    # Steps 0, 4, 8 and 9 survive: 1-3 are bad forecast values, 5-7 are bad observations.
    assert result.overall is not None
    assert result.overall.n == 4
    assert result.overall.model.bias == pytest.approx(1.0)
    assert result.overall.model.rmse == pytest.approx(1.0)


def test_scoring_needs_at_least_one_gauge(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no gauges"):
        _ = run_day(date(2026, 11, 28), HIS_FIXTURES, tmp_path, FakeNoaa(), ())


# --- which days are due -------------------------------------------------------------------


def state(status: str, attempts: int, hours_ago: float, now: datetime) -> DayState:
    return DayState(status, attempts, now - timedelta(hours=hours_ago))


def test_yesterday_waits_for_the_scoring_hour_and_older_days_do_not() -> None:
    before = days_to_run(utc(2026, 11, 29, 21, 59), {}, SCHEDULE)
    assert before == [date(2026, 11, 27), date(2026, 11, 26)]  # open since 22:00 on their own days
    assert days_to_run(utc(2026, 11, 29, 22), {}, SCHEDULE)[0] == date(2026, 11, 28)


def test_a_look_back_of_one_day_is_accepted() -> None:
    one = Schedule(hour_utc=22, lookback_days=1, max_attempts=3, retry_gap_s=7200.0)
    assert days_to_run(utc(2026, 11, 29, 22), {}, one) == [date(2026, 11, 28)]


def test_every_unscored_day_in_the_look_back_is_due_after_the_hour_newest_first() -> None:
    assert days_to_run(utc(2026, 11, 29, 22), {}, SCHEDULE) == [
        date(2026, 11, 28),
        date(2026, 11, 27),
        date(2026, 11, 26),
    ]


def test_today_is_never_due_and_an_ok_day_is_not_scored_again() -> None:
    now = utc(2026, 11, 29, 23)
    states = {date(2026, 11, 28): state("ok", 1, 1, now)}
    assert date(2026, 11, 29) not in days_to_run(now, states, SCHEDULE)
    assert date(2026, 11, 28) not in days_to_run(now, states, SCHEDULE)


@pytest.mark.parametrize("status", ["partial", "missing", "failed"])
def test_an_open_day_is_retried_only_after_the_gap_and_below_the_attempt_limit(
    status: str,
) -> None:
    now = utc(2026, 11, 29, 23)
    day = date(2026, 11, 28)
    ok = {date(2026, 11, 27): state("ok", 1, 1, now), date(2026, 11, 26): state("ok", 1, 1, now)}
    assert day in days_to_run(now, {**ok, day: state(status, 1, 2.0, now)}, SCHEDULE)  # at the gap
    assert day not in days_to_run(now, {**ok, day: state(status, 1, 1.99, now)}, SCHEDULE)
    assert day in days_to_run(now, {**ok, day: state(status, 2, 5, now)}, SCHEDULE)
    assert day not in days_to_run(now, {**ok, day: state(status, 3, 5, now)}, SCHEDULE)


def test_a_retry_is_due_after_midnight() -> None:
    now = utc(2026, 11, 30, 3)
    done = {date(2026, 11, 28): state("ok", 1, 5, now), date(2026, 11, 27): state("ok", 1, 5, now)}
    states = {**done, date(2026, 11, 29): state("failed", 1, 5, now)}
    assert days_to_run(now, states, SCHEDULE) == [date(2026, 11, 29)]


@pytest.mark.parametrize(("attempts", "gap_h"), [(1, 2), (2, 4), (3, 8), (4, 16), (5, 32)])
def test_the_retry_gap_doubles_after_each_try(attempts: int, gap_h: int) -> None:
    now = utc(2026, 11, 30, 23)
    day = date(2026, 11, 29)
    six = Schedule(hour_utc=22, lookback_days=1, max_attempts=6, retry_gap_s=7200.0)
    assert days_to_run(now, {day: state("failed", attempts, gap_h, now)}, six) == [day]
    assert days_to_run(now, {day: state("failed", attempts, gap_h - 0.01, now)}, six) == []
    assert days_to_run(now, {day: state("failed", 6, 1000, now)}, six) == []


def test_an_attempt_stamped_in_the_future_does_not_block_the_retry() -> None:
    now = utc(2026, 11, 29, 23)
    ahead = {date(2026, 11, 28): state("failed", 1, -240, now)}  # a clock 10 days ahead
    assert date(2026, 11, 28) in days_to_run(now, ahead, SCHEDULE)


def test_a_fuller_result_ranks_higher() -> None:
    worst_to_best = [
        result_rank("failed", 0, 0, 0),
        result_rank("missing", 0, 0, 0),
        result_rank("partial", 7, 1, 200),
        result_rank("partial", 5, 23, 4000),
        result_rank("partial", 6, 21, 4000),
        result_rank("partial", 6, 22, 4000),
        result_rank("partial", 2, 9, 4001),
        result_rank("ok", 1, 20, 1),
    ]
    assert worst_to_best == sorted(worst_to_best)
    assert len(set(worst_to_best)) == len(worst_to_best)


def test_the_look_back_does_not_reach_older_days() -> None:
    assert date(2026, 11, 25) not in days_to_run(utc(2026, 11, 29, 22), {}, SCHEDULE)


def test_the_schedule_follows_the_utc_date_whatever_the_zone_of_now() -> None:
    from datetime import timezone  # noqa: PLC0415  # only this test needs a zone

    pacific = timezone(timedelta(hours=-8))
    now = datetime(2026, 11, 29, 15, 0, tzinfo=pacific)  # 23:00Z on the 29th
    assert days_to_run(now, {}, SCHEDULE)[0] == date(2026, 11, 28)


def test_days_to_run_rejects_a_naive_time_and_a_zero_look_back() -> None:
    with pytest.raises(ValueError, match="time zone"):
        _ = days_to_run(datetime(2026, 11, 29, 23), {}, SCHEDULE)  # noqa: DTZ001  naive on purpose
    with pytest.raises(ValueError, match="lookback_days"):
        _ = days_to_run(utc(2026, 11, 29, 23), {}, Schedule(22, 0, 3, 7200.0))
