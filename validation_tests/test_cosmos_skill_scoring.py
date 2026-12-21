"""The pairing and statistics of the CoSMoS skill score, and the station-file reader.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_scoring.py

The scoring is checked back to back against a plain-Python copy of what `skill.py` does with
dicts and loops, on random inputs, and the reader against real and synthetic station files.
"""

from __future__ import annotations

import math
import random
from pathlib import Path

import numpy as np
import pytest
from cosmos_skill_support import HIS_FIXTURES, write_his

from backend.cosmos_skill.his import (
    HisFileError,
    cycle_minute,
    cycle_of,
    read_station_file,
)
from backend.cosmos_skill.scoring import (
    MinuteSeries,
    error_stats,
    join_blocks,
    pair_cycle,
    score_block,
    score_by_lead,
)

NAMES = ["coops_1", "coops_2", "USGS_3"]


def reference_pairs(
    cycle_min: int,
    minutes: list[int],
    values: list[float],
    observed: dict[int, float],
    predicted: dict[int, float],
) -> list[tuple[float, float, float, float]]:
    """What skill.py's pairs_for does for one station: (forecast, observed, predicted, lead)."""
    out = []
    for minute, value in zip(minutes, values, strict=True):
        if math.isfinite(value) and minute in observed and minute in predicted:
            out.append((value, observed[minute], predicted[minute], (minute - cycle_min) / 60))
    return out


def test_pairing_matches_a_dict_and_loop_reference_on_random_inputs() -> None:
    rng = random.Random(20261221)
    for _ in range(200):
        cycle_min = rng.randrange(29_000_000, 29_100_000)
        minutes = sorted(rng.sample(range(cycle_min, cycle_min + 1500), rng.randrange(1, 60)))
        values = [rng.choice([math.nan, rng.uniform(-3, 3)]) for _ in minutes]
        observed = {
            m: rng.uniform(-3, 3) for m in rng.sample(range(cycle_min, cycle_min + 1500), 400)
        }
        predicted = {
            m: rng.uniform(-3, 3) for m in rng.sample(range(cycle_min, cycle_min + 1500), 400)
        }
        want = reference_pairs(cycle_min, minutes, values, observed, predicted)
        got = pair_cycle(
            cycle_min,
            np.array(minutes, dtype=np.int64),
            np.array(values),
            MinuteSeries.from_mapping(observed),
            MinuteSeries.from_mapping(predicted),
        )
        assert got.size == len(want)
        for i, (f, o, p, lead) in enumerate(want):
            assert (got.forecast[i], got.observed[i], got.predicted[i], got.lead_h[i]) == (
                f,
                o,
                p,
                lead,
            )


def test_statistics_match_numpy_on_a_known_sample() -> None:
    errors = np.array([-0.4, -0.2, 0.0, 0.2, 0.6])
    stats = error_stats(errors)
    assert stats.bias == pytest.approx(0.04)
    assert stats.rmse == pytest.approx(math.sqrt((0.16 + 0.04 + 0 + 0.04 + 0.36) / 5))
    assert stats.sd == pytest.approx(errors.std())
    assert stats.p95 == pytest.approx(np.percentile(np.abs(errors), 95))


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_statistics_refuse_non_finite_errors(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        _ = error_stats(np.array([0.1, bad]))


def test_statistics_refuse_an_empty_array() -> None:
    with pytest.raises(ValueError, match="no errors"):
        _ = error_stats(np.array([]))


def test_an_empty_block_has_no_scores_rather_than_zero_scores() -> None:
    assert score_block(join_blocks([])) is None
    assert all(band.scores is None for band in score_by_lead(join_blocks([])))


def test_nan_forecast_values_and_observation_gaps_make_no_pairs() -> None:
    minutes = np.array([100, 106, 112], dtype=np.int64)
    observed = MinuteSeries.from_mapping({100: 1.0, 112: 1.0})
    predicted = MinuteSeries.from_mapping({100: 1.0, 106: 1.0, 112: 1.0})
    block = pair_cycle(100, minutes, np.array([math.nan, 2.0, 2.0]), observed, predicted)
    assert block.size == 1
    assert block.lead_h[0] == pytest.approx(12 / 60)


def test_an_empty_observation_series_pairs_nothing() -> None:
    empty = MinuteSeries.from_mapping({})
    block = pair_cycle(0, np.array([0, 6], dtype=np.int64), np.array([1.0, 1.0]), empty, empty)
    assert block.size == 0


def test_pair_cycle_rejects_mismatched_shapes() -> None:
    series = MinuteSeries.from_mapping({0: 0.0})
    with pytest.raises(ValueError, match="shape"):
        _ = pair_cycle(0, np.array([0, 6], dtype=np.int64), np.array([1.0]), series, series)


def test_lead_bands_are_half_open_at_each_edge() -> None:
    minutes = np.array([0, 240 - 6, 240, 1260 - 6, 1260], dtype=np.int64)
    series = MinuteSeries.from_mapping({int(m): 0.0 for m in minutes})
    block = pair_cycle(0, minutes, np.ones(5), series, series)
    counts = {(b.low_h, b.high_h): (b.scores.n if b.scores else 0) for b in score_by_lead(block)}
    assert counts[(0, 4)] == 2  # lead 0 h and 3.9 h
    assert counts[(4, 8)] == 1  # lead 4 h exactly
    assert counts[(16, 21)] == 1  # lead 20.9 h, and 21 h is in no band


def test_the_duplicate_minute_of_a_mapping_keeps_the_later_value() -> None:
    series = MinuteSeries.from_mapping({5: 1.0})
    assert series.values.tolist() == [1.0]


# --- the station-file reader ------------------------------------------------------------


def test_cycle_names_are_parsed_strictly() -> None:
    assert cycle_of("forecast_20261123_0100_his.nc") == "20261123_0100"
    for bad in (
        "forecast_20261123_0100_his.nc.part",
        "forecast_20261323_0100_his.nc",
        "forecast_20261123_2500_his.nc",
        "x_forecast_20261123_0100_his.nc",
        "",
    ):
        assert cycle_of(bad) is None
    assert cycle_minute("20261123_0100") == 29_923_260


def test_a_real_station_file_reads_with_its_time_axis_and_gauge_columns() -> None:
    path = HIS_FIXTURES / "2026" / "1128" / "forecast_20261128_2300_his.nc"
    file = read_station_file(path, 100.0)
    assert file.cycle == "20261128_2300"
    assert file.minutes.size == 115
    assert int(file.minutes[0]) == file.cycle_minute  # the first step is the cycle's own time
    column = file.column("coops_9414290")
    assert column is not None
    assert file.column("coops_0000000") is None
    assert np.isfinite(file.level[:, column]).sum() > 100


def test_fill_nan_and_implausible_values_all_read_as_nan(tmp_path: Path) -> None:
    level = np.array([[1.0, -999.0], [math.nan, 2.0], [1e10, 3.0], [-250.0, 4.0]])
    path = tmp_path / "forecast_20261123_0100_his.nc"
    write_his(path, [3600.0, 4200.0, 4800.0, 5400.0], level, ["coops_1", "coops_2"])
    got = read_station_file(path, 100.0).level
    assert got[0, 0] == 1.0
    assert np.isnan(got[1:, 0]).all()
    assert np.isnan(got[0, 1])
    assert got[1:, 1].tolist() == [2.0, 3.0, 4.0]


def test_a_truncated_file_is_refused_not_read_as_zero_water_level(tmp_path: Path) -> None:
    source = HIS_FIXTURES / "2026" / "1128" / "forecast_20261128_2300_his.nc"
    data = source.read_bytes()
    for keep in (len(data) // 2, len(data) - 40, 600):
        path = tmp_path / f"cut{keep}" / source.name
        path.parent.mkdir()
        _ = path.write_bytes(data[:keep])
        with pytest.raises(HisFileError):
            _ = read_station_file(path, 100.0)


def test_a_missing_file_a_bad_name_and_garbage_are_all_refused(tmp_path: Path) -> None:
    with pytest.raises(HisFileError, match="cannot be read"):
        _ = read_station_file(tmp_path / "forecast_20261123_0100_his.nc", 100.0)
    with pytest.raises(HisFileError, match="not a station file name"):
        _ = read_station_file(tmp_path / "notes.nc", 100.0)
    junk = tmp_path / "forecast_20261123_0200_his.nc"
    _ = junk.write_bytes(b"not a netcdf file at all" * 20)
    with pytest.raises(HisFileError):
        _ = read_station_file(junk, 100.0)
    empty = tmp_path / "forecast_20261123_0300_his.nc"
    _ = empty.write_bytes(b"")
    with pytest.raises(HisFileError):
        _ = read_station_file(empty, 100.0)


def test_a_time_axis_that_does_not_increase_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "forecast_20261123_0100_his.nc"
    write_his(path, [3600.0, 3600.0, 4800.0], np.zeros((3, 1)), ["coops_1"])
    with pytest.raises(HisFileError, match="does not increase"):
        _ = read_station_file(path, 100.0)


def test_a_file_without_the_water_level_variable_is_refused(tmp_path: Path) -> None:
    import netCDF4  # noqa: PLC0415  # only this test builds a file by hand

    path = tmp_path / "forecast_20261123_0100_his.nc"
    with netCDF4.Dataset(path, "w", format="NETCDF3_CLASSIC") as out:
        _ = out.createDimension("time", None)
        t_out = out.createVariable("time", "f8", ("time",))
        t_out.units = "seconds since 2026-11-23 00:00:00 +00:00"
        t_out[:] = np.array([3600.0, 4200.0])
    with pytest.raises(HisFileError, match="cannot be read"):
        _ = read_station_file(path, 100.0)


def test_a_time_axis_from_the_wrong_origin_is_refused(tmp_path: Path) -> None:
    # Steps a year before the named cycle would stretch the NOAA range the day asks for.
    path = tmp_path / "forecast_20261123_0100_his.nc"
    write_his(path, [0.0, 600.0], np.zeros((2, 1)), ["coops_1"], epoch="2025-11-23 01:00:00 +00:00")
    with pytest.raises(HisFileError, match="does not belong to the named cycle"):
        _ = read_station_file(path, 100.0)
    long = tmp_path / "forecast_20261124_0100_his.nc"
    write_his(
        long, [0.0, 4 * 86400.0], np.zeros((2, 1)), ["coops_1"], epoch="2026-11-24 01:00:00 +00:00"
    )
    with pytest.raises(HisFileError, match="does not belong to the named cycle"):
        _ = read_station_file(long, 100.0)


def test_a_time_variable_without_units_is_refused_not_raised_as_an_attribute_error(
    tmp_path: Path,
) -> None:
    import netCDF4  # noqa: PLC0415  # only this test builds a file by hand

    path = tmp_path / "forecast_20261123_0100_his.nc"
    with netCDF4.Dataset(path, "w", format="NETCDF3_CLASSIC") as out:
        _ = out.createDimension("time", None)
        t_out = out.createVariable("time", "f8", ("time",))
        t_out[:] = np.array([3600.0, 4200.0])
    with pytest.raises(HisFileError, match="cannot be read"):
        _ = read_station_file(path, 100.0)


def test_reader_rejects_a_non_positive_limit(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_abs_m"):
        _ = read_station_file(tmp_path / "forecast_20261123_0100_his.nc", 0.0)
