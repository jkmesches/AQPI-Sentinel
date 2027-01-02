"""Download the usual flow of each stream gauge for each day of the year, from USGS.

Writes `backend/reference/flow_percentiles.csv.gz`, which the backend compares the newest readings
with to color the map's gauges. Run from anywhere in the repo:

    python scripts/fetch_flow_percentiles.py

It takes about three minutes. USGS recomputes the percentiles as it approves more data, so a run a
year is enough, and one after the gauge list changes.

The numbers come from USGS's statistics service, whose page at
https://waterdata.usgs.gov/statistics-documentation/ explains them. The older service,
waterservices.usgs.gov/nwis/stat, is being turned off between November 2026 and February 2027.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import requests

STATISTICS_URL = "https://api.waterdata.usgs.gov/statistics/v0/observationNormals"
REPO = Path(__file__).resolve().parent.parent
GAUGE_LIST = REPO / "backend" / "reference" / "stream_sites.csv"
OUTPUT = REPO / "backend" / "reference" / "flow_percentiles.csv.gz"

DISCHARGE = "00060"
UNIT = "ft^3/s"
DAILY_MEAN = "00003"
PERCENTILES = ("5", "10", "25", "50", "75", "90", "95")
# USGS's National Water Dashboard doesn't rank a gauge with less.
# https://dashboard.waterdata.usgs.gov/app/nwd/en/
MIN_YEARS = 20
# One more than USGS gives for a flow, so rounding can't move a reading to the other side.
DIGITS = 4

# The same list as in `backend/flow_percentiles.py`, which has the reason.
RANKED_TIDAL = frozenset({"11447650"})

STATIONS_PER_REQUEST = 20  # about 2 MB an answer
MAX_PAGES = 20
REQUEST_TIMEOUT_S = 180

# 326 stations had percentiles on 2027-01-01, and records only grow. Fewer means that an answer
# was short or that the service changed.
MIN_STATIONS = 320
MAX_FILE_BYTES = 2_000_000

Days = dict[str, tuple[float, ...]]
"""The flow at each of `PERCENTILES`, by day as `MM-DD`, in cubic feet per second."""


def stations_to_rank(path: Path) -> list[str]:
    """Read which gauges measure the whole flow of a river, without tides or in `RANKED_TIDAL`.

    Args:
        path: The stream gauge list.

    Returns:
        Their USGS station numbers.

    Raises:
        OSError: If the list can't be read.
        KeyError: If a column is missing.
    """
    with path.open(newline="", encoding="utf-8") as handle:
        return [
            row["SiteNo"]
            for row in csv.DictReader(handle)
            if row["Kind"] == "river" and (row["Tidal"] != "yes" or row["SiteNo"] in RANKED_TIDAL)
        ]


def get_json(params: Sequence[tuple[str, str]]) -> dict[str, object]:
    """Ask the statistics service.

    Args:
        params: The query.

    Returns:
        The decoded object.

    Raises:
        requests.RequestException: If the request fails.
        TypeError: If the answer isn't an object.
    """
    response = requests.get(STATISTICS_URL, params=list(params), timeout=REQUEST_TIMEOUT_S)
    response.raise_for_status()
    body: object = response.json()
    if not isinstance(body, dict):
        raise TypeError(f"the service answered {str(body)[:200]}")
    return body


def fetch_features(stations: Sequence[str]) -> list[dict[str, object]]:
    """Fetch the day-of-year percentiles of some stations.

    Args:
        stations: USGS station numbers.

    Returns:
        One GeoJSON feature per station that has any.

    Raises:
        requests.RequestException: If a request fails.
        ValueError: If an answer is malformed or has too many pages.
    """
    query = [
        *(("monitoring_location_id", f"USGS-{station}") for station in stations),
        ("parameter_code", DISCHARGE),
        ("normal_type", "DOY"),
        ("computation_type", "percentile"),
    ]
    features: list[dict[str, object]] = []
    token = ""
    for _ in range(MAX_PAGES):
        body = get_json([*query, ("next_token", token)] if token else query)
        page = body.get("features")
        if not isinstance(page, list):
            raise TypeError("the answer has no list of features")
        features += page
        token = str(body.get("next") or "")
        if not token:
            return features
    raise ValueError(f"more than {MAX_PAGES} pages")


def read_day(entry: Mapping[str, object]) -> tuple[float, ...] | None:
    """Read the percentiles of one day.

    Args:
        entry: The service's object for the day.

    Returns:
        The flow at each of `PERCENTILES`, or None for a day with under 20 years of data or a
        value that isn't a number.

    Raises:
        TypeError: If a field has the wrong type.
        ValueError: If the day has other percentiles, or they don't rise.
    """
    count, values, percentiles = (entry[k] for k in ("sample_count", "values", "percentiles"))
    if not (isinstance(count, int) and isinstance(values, list) and isinstance(percentiles, list)):
        raise TypeError(f"{entry['time_of_year']}: no count, values, or percentiles")
    if count < MIN_YEARS:
        return None
    if tuple(map(str, percentiles)) != PERCENTILES:
        raise ValueError(f"{entry['time_of_year']}: percentiles {percentiles}")
    flows = tuple(float(value) for value in values)
    if not all(map(math.isfinite, flows)):
        return None
    if len(flows) != len(PERCENTILES) or list(flows) != sorted(flows):
        raise ValueError(f"{entry['time_of_year']}: {values} doesn't rise")
    return flows


def read_station(series: Iterable[Mapping[str, object]]) -> Days:
    """Choose a station's daily means, and read their percentiles.

    Args:
        series: The station's statistics, one object per time series. A few stations have more
            than one of daily means, and the one with the most days that can be ranked is used.

    Returns:
        The percentiles of each day with enough years. Empty where the flow reverses at times,
        since USGS doesn't rank such a stream.

    Raises:
        ValueError: If the unit isn't cubic feet per second, or a day is malformed.
    """
    best: Days = {}
    for one in series:
        if one["parent_statistic_id"] != DAILY_MEAN:
            continue
        if one["parameter_code"] != DISCHARGE or one["unit_of_measure"] != UNIT:
            raise ValueError(f"{one['parameter_code']} in {one['unit_of_measure']}")
        entries = one["values"]
        if not isinstance(entries, list):
            raise TypeError("a series has no days")
        days = {str(e["time_of_year"]): flows for e in entries if (flows := read_day(e))}
        if len(days) > len(best):
            best = days
    reverses = any(flows[0] < 0 for flows in best.values())
    return {} if reverses else best


def read_features(features: Iterable[Mapping[str, object]]) -> dict[str, Days]:
    """Read the percentiles out of the service's answer.

    Args:
        features: What the service gave.

    Returns:
        The percentiles by station. A station that can't be ranked on any day isn't there.

    Raises:
        KeyError: If a field is missing.
        ValueError: If a station's numbers are malformed.
    """
    found: dict[str, Days] = {}
    for feature in features:
        props = feature["properties"]
        if not isinstance(props, dict):
            raise TypeError("a feature has no properties")
        days = read_station(props["data"])
        if days:
            found[str(props["monitoring_location_id"]).removeprefix("USGS-")] = days
    return found


def rounded(flow: float) -> str:
    """Write a flow with the digits worth keeping.

    Args:
        flow: Cubic feet per second, zero or more.

    Returns:
        The shortest decimal with `DIGITS` significant digits.
    """
    if flow == 0:
        return "0"
    places = DIGITS - 1 - math.floor(math.log10(flow))
    value = round(flow, places)
    return str(int(value)) if value == int(value) else repr(value)


def table_text(stations: Mapping[str, Days]) -> str:
    """Lay out the table, with a row per station and percentile and a column per day.

    Args:
        stations: The percentiles by station.

    Returns:
        CSV text. A day that can't be ranked has empty cells.
    """
    days = sorted({day for known in stations.values() for day in known})
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["SiteNo", "Percentile", *days])
    for station, known in sorted(stations.items()):
        for index, percentile in enumerate(PERCENTILES):
            cells = (rounded(known[day][index]) if day in known else "" for day in days)
            writer.writerow([station, percentile, *cells])
    return out.getvalue()


def write_table(stations: Mapping[str, Days], path: Path) -> None:
    """Check the result, write it, and print its size.

    Args:
        stations: The percentiles by station.
        path: Where to write the compressed table.

    Raises:
        ValueError: If there are too few stations, a day of the year is missing, or the file would
            be too large. The old file then stays.
        OSError: If the file can't be written.
    """
    text = table_text(stations)
    columns = len(text[: text.index("\n")].split(",")) - 2
    # Without a time in its header, the same numbers give the same file.
    data = gzip.compress(text.encode("utf-8"), mtime=0)
    summary = f"{len(stations)} stations, {columns} days, {len(data)} bytes"
    if len(stations) < MIN_STATIONS or columns != 366 or len(data) > MAX_FILE_BYTES:
        raise ValueError(f"not written: {summary}")
    # Beside the target and then in its place, so a full disk can't destroy the old file.
    partial = path.with_name(f"{path.name}.partial")
    try:
        _ = partial.write_bytes(data)
        _ = partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    print(f"{path.name}: {summary} ({len(text) / 1e6:.1f} MB as text)")


def main(argv: Sequence[str]) -> int:
    """Build the file.

    Args:
        argv: The arguments after the program name.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(description="Download USGS's flow percentiles by day.")
    _ = parser.add_argument("--out", type=Path, default=OUTPUT, help="output file")
    args = parser.parse_args(argv)
    wanted = stations_to_rank(GAUGE_LIST)
    found: dict[str, Days] = {}
    for start in range(0, len(wanted), STATIONS_PER_REQUEST):
        found |= read_features(fetch_features(wanted[start : start + STATIONS_PER_REQUEST]))
    write_table(found, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
