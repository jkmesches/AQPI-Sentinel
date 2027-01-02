"""Ranking a gauge's flow among those of its calendar day, and what the map's gauge list says of it.

Run with:

    python -m pytest validation_tests/test_flow_percentiles.py

The usual flows of most tests are small made-up tables. The last group reads the file that ships.
"""

from __future__ import annotations

import csv
import gzip
import itertools
import math
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend import flow_percentiles as flow  # noqa: E402  path set up above
from backend.stream_files import Reading  # noqa: E402  path set up above

NOW = datetime(2027, 1, 1, 20, 20, tzinfo=UTC)
HOUR = timedelta(hours=1)
# The flow at the 5th, 10th, 25th, 50th, 75th, 90th, and 95th percentile.
USUAL = (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0)


# ---- the unit


@pytest.mark.parametrize("cfs", [0.01, 0.07, 1.0, 5.13, 99.9, 1234.0, 48800.0, 612000.0, -269.0])
def test_a_reading_comes_back_as_usgs_reported_it(cfs: float) -> None:
    """The observations file is written as cubic feet times this factor, to six decimals."""
    cell = f"{cfs * 0.028316846592:.6f}"
    assert flow.to_cfs(float(cell)) == cfs


def test_a_cubic_meter_is_35_cubic_feet() -> None:
    assert flow.to_cfs(1.0) == 35.315


# ---- the percentile


@pytest.mark.parametrize(
    ("cfs", "percentile", "bound", "level"),
    [
        (0.5, 5, "below", "much_below"),
        (1.0, 5, "", "much_below"),
        (1.999, 9, "", "much_below"),
        (2.0, 10, "", "below"),
        (4.999, 24, "", "below"),
        (5.0, 25, "", "normal"),
        (7.5, 37, "", "normal"),
        (10.0, 50, "", "normal"),
        (10.2, 51, "", "normal"),
        (15.0, 63, "", "normal"),
        (20.0, 75, "", "normal"),
        (20.001, 76, "", "above"),
        (50.0, 90, "", "above"),
        (50.001, 91, "", "much_above"),
        (100.0, 95, "", "much_above"),
        (100.001, 95, "above", "much_above"),
        (1e9, 95, "above", "much_above"),
    ],
)
def test_each_edge_of_each_class(
    cfs: float, percentile: int, bound: flow.Bound, level: flow.Level
) -> None:
    assert flow.standing(cfs, USUAL) == flow.Standing(percentile, bound, level)


def test_more_water_never_ranks_lower() -> None:
    order = ["much_below", "below", "normal", "above", "much_above"]
    ranks = [flow.standing(n / 50, USUAL) for n in range(1, 6000)]
    found = [(r.percentile, order.index(r.level)) for r in ranks if r is not None]
    assert len(found) == 5999
    assert found == sorted(found)


@pytest.mark.parametrize("cfs", [0.0, -0.0, -5.0, math.nan, math.inf, -math.inf])
def test_still_reversed_or_unreadable_water_is_not_ranked(cfs: float) -> None:
    assert flow.standing(cfs, USUAL) is None


def test_a_steady_release_at_its_usual_flow_is_normal() -> None:
    """The flow equals the 25th to the 90th percentile, which would also allow above normal."""
    steady = (4.0, 5.0, 10.0, 10.0, 10.0, 10.0, 60.0)
    assert flow.standing(10.0, steady) == flow.Standing(50, "", "normal")
    low = (10.0, 10.0, 10.0, 12.0, 20.0, 30.0, 60.0)
    assert flow.standing(10.0, low) == flow.Standing(25, "", "normal")


def test_any_water_in_a_creek_that_is_usually_dry() -> None:
    assert flow.standing(0.5, (0.0,) * 7) == flow.Standing(95, "above", "much_above")
    mostly = (0.0, 0.0, 0.0, 0.0, 0.0, 3.0, 9.0)
    assert flow.standing(1.0, mostly) == flow.Standing(80, "", "above")


# ---- the day


@pytest.mark.parametrize(
    ("when", "day"),
    [
        (datetime(2027, 1, 1, 7, 59, tzinfo=UTC), "12-31"),
        (datetime(2027, 1, 1, 8, 0, tzinfo=UTC), "01-01"),
        (datetime(2027, 7, 1, 6, 59, tzinfo=UTC), "06-30"),
        (datetime(2027, 7, 1, 7, 0, tzinfo=UTC), "07-01"),
        (datetime(2028, 2, 29, 20, 0, tzinfo=UTC), "02-29"),
    ],
)
def test_the_day_is_the_one_at_the_gauges(when: datetime, day: str) -> None:
    assert flow.day_of(when) == day


# ---- the file


def lines(**cells: list[str]) -> list[list[str]]:
    """Write a table of one day, with each station's seven cells."""
    table = [["SiteNo", "Percentile", "01-01"]]
    for site, values in cells.items():
        table += [[site, str(p), v] for p, v in zip(flow.PERCENTILES, values, strict=False)]
    return table


GOOD = [str(v) for v in USUAL]


def test_a_station_has_its_seven_flows() -> None:
    assert flow.parse_normals(lines(a=GOOD), {"01-01"}) == {"01-01": {"a": USUAL}}


@pytest.mark.parametrize(
    "cells",
    [
        [""] * 7,
        [*GOOD[:6], ""],
        [*GOOD[:6], "nan"],
        [*GOOD[:6], "inf"],
        [*GOOD[:6], "much"],
        GOOD[:6],
        GOOD[::-1],
        ["-1", *GOOD[1:]],
    ],
)
def test_a_station_with_an_odd_number_is_left_out_alone(cells: list[str]) -> None:
    found = flow.parse_normals(lines(odd=cells, good=GOOD), {"01-01"})
    assert found == {"01-01": {"good": USUAL}}


@pytest.mark.parametrize(
    "table",
    [
        [],
        [["a", "b"]],
        [["COMID", "Percentile", "01-01"], *([["1", str(p), "3"] for p in flow.PERCENTILES])],
        [["SiteNo", "Percentile", "01-02"]],
        [["SiteNo", "Percentile", "01-01"], ["a", "5"]],
    ],
)
def test_another_table_is_refused(table: list[list[str]]) -> None:
    with pytest.raises(flow.BadPercentilesError):
        _ = flow.parse_normals(table, {"01-01"})


def compressed(path: Path, text: str) -> bytes:
    """Write a compressed file, and return its bytes."""
    data = gzip.compress(text.encode(), mtime=0)
    _ = path.write_bytes(data)
    return data


def test_a_damaged_file_is_refused_wherever_it_ends(tmp_path: Path) -> None:
    path = tmp_path / "table.csv.gz"
    text = "\n".join(",".join(row) for row in lines(a=GOOD)) + "\n"
    whole = compressed(path, text)
    assert flow.read_normals({"01-01"}, path)["01-01"] == {"a": USUAL}
    for length in range(len(whole)):
        _ = path.write_bytes(whole[:length])
        with pytest.raises((flow.BadPercentilesError, OSError)):
            _ = flow.read_normals({"01-01"}, path)
    flipped = bytearray(whole)
    flipped[len(whole) // 2] ^= 0xFF
    _ = path.write_bytes(flipped)
    with pytest.raises((flow.BadPercentilesError, OSError)):
        _ = flow.read_normals({"01-01"}, path)


def test_a_huge_or_unreadable_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "table.csv.gz"
    with pytest.raises(FileNotFoundError):
        _ = flow.read_normals({"01-01"}, path)
    _ = path.write_bytes(gzip.compress(b"\xff\xfe\x00"))
    with pytest.raises(flow.BadPercentilesError):
        _ = flow.read_normals({"01-01"}, path)
    monkeypatch.setattr(flow, "MAX_TEXT_BYTES", 10)
    _ = compressed(path, "SiteNo,Percentile,01-01\n")
    with pytest.raises(flow.BadPercentilesError, match="over 10 bytes"):
        _ = flow.read_normals({"01-01"}, path)


# ---- the list


def site(number: str = "1", kind: str = "river", *, tidal: bool = False) -> dict[str, object]:
    """Return one entry of the gauge list."""
    return {"site_no": number, "kind": kind, "tidal": tidal, "status": "B", "comid": "7"}


def read(cfs: float, age: timedelta = HOUR, at: datetime = NOW) -> Reading:
    """Return a reading of some hours ago, in the file's unit."""
    return Reading(at - age, cfs * 0.028316846592)


NORMALS: flow.Normals = {"01-01": {"1": USUAL}}


def test_a_ranked_gauge_says_what_it_was_compared_with() -> None:
    (found,) = flow.describe([site()], {"1": read(60.0)}, NORMALS, NOW)
    assert found == {
        **site(),
        "status": "R",
        "flow_m3s": pytest.approx(1.699, abs=1e-3),
        "flow_at": "2027-01-01T19:20Z",
        "percentile": 91,
        "percentile_bound": "",
        "flow_class": "much_above",
        "flow_day": "01-01",
    }


def test_a_gauge_that_sent_nothing_is_only_listed() -> None:
    assert flow.describe([site()], {}, NORMALS, NOW) == [site()]


@pytest.mark.parametrize(
    ("age_h", "ranked"), [(-0.01, False), (0, True), (4, True), (4.01, False), (23, False)]
)
def test_a_reading_counts_for_four_hours(age_h: float, ranked: bool) -> None:  # noqa: FBT001  a parametrized case
    reading = {"1": read(60.0, timedelta(hours=age_h))}
    (found,) = flow.describe([site()], reading, {**NORMALS, "12-31": {"1": USUAL}}, NOW)
    assert found["status"] == "R"
    assert ("flow_class" in found, "flow_at" in found) == (ranked, ranked)


@pytest.mark.parametrize(
    "gauge",
    [
        site(kind="canal"),
        site(kind="reservoir"),
        site(kind="release"),
        site(kind=""),
        site(tidal=True),
        site("2"),
    ],
)
def test_a_gauge_that_says_nothing_of_its_river_has_a_flow_and_no_class(
    gauge: dict[str, object],
) -> None:
    readings = {"1": read(60.0), "2": read(60.0)}
    (found,) = flow.describe([gauge], readings, NORMALS, NOW)
    assert "flow_m3s" in found
    assert not {"flow_class", "percentile", "percentile_bound", "flow_day"} & set(found)


FREEPORT = "11447650"


def at_freeport(now_cfs: float, mean_cfs: float | None) -> dict[str, object]:
    """Describe Freeport with a newest reading and a 24-hour mean."""
    newest = read(now_cfs)
    mean = None if mean_cfs is None else mean_cfs * flow.M3_PER_FT3
    readings = {FREEPORT: Reading(newest.hour, newest.flow_m3s, mean)}
    normals: flow.Normals = {"01-01": {FREEPORT: USUAL}}
    (found,) = flow.describe([site(FREEPORT, tidal=True)], readings, normals, NOW)
    return found


@pytest.mark.parametrize("now_cfs", [-3.0, 1.0, 60.0])
def test_freeport_is_ranked_by_its_mean_at_any_tide(now_cfs: float) -> None:
    found = at_freeport(now_cfs, 60.0)
    assert (found["percentile"], found["flow_class"]) == (91, "much_above")
    assert found["flow_mean_m3s"] == pytest.approx(60.0 * flow.M3_PER_FT3)
    assert found["flow_m3s"] == pytest.approx(now_cfs * flow.M3_PER_FT3)


def test_freeport_has_no_class_without_a_mean() -> None:
    assert not {"flow_class", "flow_mean_m3s"} & set(at_freeport(60.0, None))


def test_a_river_without_tides_is_ranked_by_its_newest_reading() -> None:
    readings = {"1": Reading(NOW - HOUR, 60.0 * flow.M3_PER_FT3, 1.0 * flow.M3_PER_FT3)}
    (found,) = flow.describe([site()], readings, NORMALS, NOW)
    assert (found["percentile"], "flow_mean_m3s" in found) == (91, False)


@pytest.mark.parametrize("cfs", [0.0, -3.0, math.nan])
def test_water_that_stands_still_or_runs_back_has_no_class(cfs: float) -> None:
    (found,) = flow.describe([site()], {"1": read(cfs)}, NORMALS, NOW)
    assert "flow_class" not in found


def test_february_29_borrows_the_day_before_where_it_has_too_few_years() -> None:
    at = datetime(2028, 2, 29, 20, 20, tzinfo=UTC)
    readings = {"1": read(60.0, at=at), "2": read(60.0, at=at)}
    assert flow.days_needed(readings, at) == {"02-28", "02-29"}
    more = tuple(10 * v for v in USUAL)
    normals: flow.Normals = {"02-28": {"1": USUAL, "2": USUAL}, "02-29": {"2": more}}
    first, second = flow.describe([site("1"), site("2")], readings, normals, at)
    assert (first["flow_day"], first["flow_class"]) == ("02-28", "much_above")
    assert (second["flow_day"], second["flow_class"]) == ("02-29", "normal")


def test_only_the_days_of_current_readings_are_needed() -> None:
    readings = {"1": read(1.0), "2": read(1.0, 15 * HOUR), "3": read(1.0, 3 * HOUR)}
    assert flow.days_needed(readings, NOW) == {"01-01"}
    early = datetime(2027, 1, 1, 9, 20, tzinfo=UTC)
    late = {"1": read(1.0, at=early), "3": read(1.0, 3 * HOUR, at=early)}
    assert flow.days_needed(late, early) == {"12-31", "01-01"}


# ---- the file that ships


def test_the_shipped_file_covers_the_year_and_the_gauge_list() -> None:
    assert flow.FILE.stat().st_size < 2_000_000
    with (ROOT / "backend" / "reference" / "stream_sites.csv").open(encoding="utf-8") as handle:
        rivers = {
            row["SiteNo"]
            for row in csv.DictReader(handle)
            if flow.comparable(row["SiteNo"], row["Kind"], row["Tidal"] == "yes")
        }
    assert rivers >= flow.RANKED_TIDAL
    first = datetime(2028, 1, 1, tzinfo=UTC)
    days = [f"{first + timedelta(days=n):%m-%d}" for n in range(366)]
    assert days[-1] == "12-31"
    normals = flow.read_normals(days)
    for day, stations in normals.items():
        assert set(stations) <= rivers, day
        assert day == "02-29" or set(stations) >= flow.RANKED_TIDAL, day
        assert len(stations) > (80 if day == "02-29" else 285), day
    values = itertools.chain.from_iterable(normals["01-01"].values())
    assert all(0 <= v < 1_000_000 for v in values)


def test_the_shipped_numbers_are_usgs_numbers_in_cubic_feet() -> None:
    """The Napa River near Napa on January 1, as the statistics service gave it on 2027-01-01.

    One more winter moves a record of 70 years a little. A slip of the unit is a factor of 35.
    """
    usual = flow.read_normals({"01-01"})["01-01"]["11458000"]
    given = (1.578, 5.09, 10.75, 59.5, 475.5, 1550.0, 3557.5)
    assert usual == pytest.approx(given, rel=0.5)
