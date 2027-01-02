"""Tests for scripts/fetch_flow_percentiles.py, with made-up answers from USGS. No network."""

from __future__ import annotations

import errno
import gzip
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_flow_percentiles as fetch  # noqa: E402  needs the scripts folder on the path

from backend import flow_percentiles  # noqa: E402  path set up above

FLOWS = ("1.0", "2.0", "5.0", "10.0", "20.0", "50.0", "100.0")
YEAR = [f"{date(2028, 1, 1) + timedelta(days=n):%m-%d}" for n in range(366)]


def day(when: str = "01-01", years: int = 70, flows: tuple[str, ...] = FLOWS) -> dict[str, Any]:
    """Build one day as the service sends it."""
    return {
        "time_of_year": when,
        "time_of_year_type": "day_of_year",
        "values": list(flows),
        "percentiles": ["5", "10", "25", "50", "75", "90", "95"],
        "sample_count": years,
        "computation": "percentile",
    }


def series(days: list[dict[str, Any]], **over: str) -> dict[str, Any]:
    """Build one time series as the service sends it, of daily means by default."""
    names = {"parameter_code": "00060", "unit_of_measure": "ft^3/s", "parent_statistic_id": "00003"}
    return {**names, **over, "values": days}


def feature(station: str, *data: dict[str, Any]) -> dict[str, Any]:
    """Build a station's feature."""
    return {"properties": {"monitoring_location_id": f"USGS-{station}", "data": list(data)}}


NUMBERS = tuple(map(float, FLOWS))


def test_a_station_has_its_flows_by_day() -> None:
    found = fetch.read_features([feature("11458000", series([day("01-01"), day("02-29")]))])
    assert found == {"11458000": {"01-01": NUMBERS, "02-29": NUMBERS}}


@pytest.mark.parametrize(("years", "kept"), [(19, False), (20, True)])
def test_a_day_needs_20_years(years: int, kept: bool) -> None:  # noqa: FBT001  a parametrized case
    found = fetch.read_features([feature("1", series([day(years=years)]))])
    assert ("1" in found) == kept


def test_a_day_without_a_number_is_left_out() -> None:
    days = [day("01-01", flows=("nan", *FLOWS[1:])), day("01-02")]
    assert fetch.read_station([series(days)]) == {"01-02": NUMBERS}


def test_only_daily_means_count_and_the_longer_record_wins() -> None:
    twice = tuple(str(2 * v) for v in NUMBERS)
    found = fetch.read_station(
        [
            series([day(when, flows=twice) for when in YEAR], parent_statistic_id="00001"),
            series([day("01-01", flows=twice)]),
            series([day("01-01"), day("01-02")]),
            series([day("01-01", flows=twice), day("01-02", flows=twice)]),
        ]
    )
    assert found == {"01-01": NUMBERS, "01-02": NUMBERS}


def test_a_creek_that_is_often_dry_is_kept() -> None:
    dry = ("0", "0", "0", "0", "0.5", "3", "9")
    found = fetch.read_features([feature("1", series([day(flows=dry)]))])
    assert found["1"]["01-01"] == (0, 0, 0, 0, 0.5, 3, 9)


def test_a_stream_that_reverses_on_any_day_is_left_out() -> None:
    days = [day("01-01"), day("01-02", flows=("-0.5", *FLOWS[1:]))]
    assert fetch.read_features([feature("1", series(days))]) == {}


@pytest.mark.parametrize(
    "over", [{"unit_of_measure": "m^3/s"}, {"unit_of_measure": ""}, {"parameter_code": "00065"}]
)
def test_another_unit_or_quantity_stops_the_run(over: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=" in "):
        _ = fetch.read_station([series([day()], **over)])


@pytest.mark.parametrize(
    "broken",
    [
        {**day(), "percentiles": ["10", "25", "50", "75", "90"]},
        day(flows=FLOWS[::-1]),
        day(flows=FLOWS[:6]),
        day(flows=("low", *FLOWS[1:])),
    ],
)
def test_a_malformed_day_stops_the_run(broken: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"01-01|low"):
        _ = fetch.read_day(broken)


@pytest.mark.parametrize("field", ["sample_count", "values", "percentiles"])
def test_a_day_without_a_field_stops_the_run(field: str) -> None:
    with pytest.raises(TypeError):
        _ = fetch.read_day({**day(), field: None})


@pytest.mark.parametrize(
    ("value", "text"),
    [(0, "0"), (0.01, "0.01"), (1.578, "1.578"), (475.5, "475.5"), (1002.7, "1003"),
     (1550.0, "1550"), (123456.7, "123500"), (9.99999, "10")],
)  # fmt: skip
def test_four_digits_are_kept(value: float, text: str) -> None:
    assert fetch.rounded(value) == text


def test_all_pages_are_fetched(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: list[dict[str, object]] = [
        {"features": [{"n": 1}], "next": "abc"},
        {"features": [{"n": 2}], "next": None},
    ]
    asked: list[dict[str, list[str]]] = []

    def answer(params: list[tuple[str, str]]) -> dict[str, object]:
        query: dict[str, list[str]] = {}
        for name, value in params:
            query.setdefault(name, []).append(value)
        asked.append(query)
        return pages[len(asked) - 1]

    monkeypatch.setattr(fetch, "get_json", answer)
    assert fetch.fetch_features(["1", "2"]) == [{"n": 1}, {"n": 2}]
    assert asked[0]["monitoring_location_id"] == ["USGS-1", "USGS-2"]
    assert asked[0]["parameter_code"] == ["00060"]
    assert asked[0]["normal_type"] == ["DOY"]
    assert asked[0]["computation_type"] == ["percentile"]
    assert "next_token" not in asked[0]
    assert asked[1]["next_token"] == ["abc"]


def test_endless_pages_and_odd_answers_stop_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetch, "get_json", lambda _: {"features": [], "next": "again"})
    with pytest.raises(ValueError, match="pages"):
        _ = fetch.fetch_features(["1"])
    monkeypatch.setattr(fetch, "get_json", lambda _: {"detail": "no"})
    with pytest.raises(TypeError):
        _ = fetch.fetch_features(["1"])


ENOUGH = fetch.MIN_STATIONS


def whole_year(count: int) -> dict[str, fetch.Days]:
    """Build stations that have each day of the year, apart from one with a single day."""
    return {str(n): dict.fromkeys(YEAR, NUMBERS) for n in range(1, count)} | {
        "single": {"07-04": NUMBERS}
    }


def test_the_backend_reads_what_the_script_writes(tmp_path: Path) -> None:
    path = tmp_path / "out.csv.gz"
    fetch.write_table(whole_year(ENOUGH), path)
    first = path.read_bytes()
    normals = flow_percentiles.read_normals({"02-29", "07-04"}, path)
    assert len(normals["07-04"]) == ENOUGH
    assert len(normals["02-29"]) == ENOUGH - 1
    assert normals["07-04"]["single"] == NUMBERS
    assert [int(p) for p in fetch.PERCENTILES] == list(flow_percentiles.PERCENTILES)
    fetch.write_table(whole_year(ENOUGH), path)
    assert path.read_bytes() == first, "the same numbers give the same file"
    assert list(tmp_path.iterdir()) == [path]


def test_a_write_that_fails_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "out.csv.gz"
    _ = path.write_bytes(b"old")
    real = Path.write_bytes

    def full_disk(self: Path, data: bytes) -> int:
        _ = real(self, data[:20])
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full_disk)
    with pytest.raises(OSError, match="No space"):
        fetch.write_table(whole_year(ENOUGH), path)
    assert path.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("trouble", ["few stations", "a missing day", "a large file"])
def test_a_doubtful_result_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str
) -> None:
    path = tmp_path / "out.csv.gz"
    _ = path.write_bytes(gzip.compress(b"old"))
    stations = whole_year(ENOUGH - 1 if trouble == "few stations" else ENOUGH)
    if trouble == "a missing day":
        for known in stations.values():
            _ = known.pop("12-31", None)
    if trouble == "a large file":
        monkeypatch.setattr(fetch, "MAX_FILE_BYTES", 100)
    with pytest.raises(ValueError, match="not written"):
        fetch.write_table(stations, path)
    assert gzip.decompress(path.read_bytes()) == b"old"


def test_the_whole_list_is_asked_for(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked: list[str] = []

    def answer(stations: list[str]) -> list[dict[str, Any]]:
        asked.extend(stations)
        return [feature(s, series([day(when) for when in YEAR])) for s in stations]

    monkeypatch.setattr(fetch, "fetch_features", answer)
    path = tmp_path / "out.csv.gz"
    assert fetch.main(["--out", str(path)]) == 0
    assert len(asked) == len(set(asked)) == 383
    assert "11458000" in asked
    assert "11447650" in asked, "Freeport, which is ranked although it's tidal"
    assert "11312676" not in asked, "the tide reaches Middle River"
    assert "10351300" not in asked, "the Truckee Canal"
    assert len(flow_percentiles.read_normals({"01-01"}, path)["01-01"]) == 383


def test_the_script_and_the_backend_rank_the_same_tidal_gauges() -> None:
    assert fetch.RANKED_TIDAL == flow_percentiles.RANKED_TIDAL
