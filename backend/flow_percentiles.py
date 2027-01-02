"""Compare each gauge's flow with what USGS measured there on the same day in other years.

The method is the one behind USGS's National Water Dashboard, which ranks a gauge's latest reading
among the daily means of its calendar day:

* The percentiles come from USGS's statistics service and ship in ``FILE``, which
  ``scripts/fetch_flow_percentiles.py`` writes.
  https://waterdata.usgs.gov/statistics-documentation/
* The classes are USGS's: under the 10th percentile, 10th to 24th, 25th to 75th, 76th to 90th, and
  over the 90th. They apply to a whole percentile.
  https://web.archive.org/web/20170515014008/https://waterwatch.usgs.gov/htmls/ptile_table_a.html
* A gauge isn't ranked with under 20 years of record, with no current reading, while its stream
  isn't flowing, or where the flow can reverse. https://dashboard.waterdata.usgs.gov/app/nwd/en/
  The gauges in ``RANKED_TIDAL`` are an exception, and their 24-hour mean is ranked.

The dashboard also has a class for a record low and a record high of the day. Those are left out,
because a record daily mean says little about one reading.
"""

from __future__ import annotations

import csv
import gzip
import io
import math
import zlib
from bisect import bisect_left
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .stream_files import Reading

FILE: Final = Path(__file__).resolve().parent / "reference" / "flow_percentiles.csv.gz"
# The percentiles the statistics service publishes.
PERCENTILES: Final = (5, 10, 25, 50, 75, 90, 95)
KEY: Final = ("SiteNo", "Percentile")
MAX_TEXT_BYTES: Final = 32 * 1024 * 1024
M3_PER_FT3: Final = 0.028316846592
# The dashboard treats an older reading as no current one (`ageHoursMax` in its map code).
READING_MAX_AGE: Final = timedelta(hours=4)
# USGS's daily means run from midnight to midnight at the gauge, and the list's gauges are all in
# California and Nevada.
GAUGE_ZONE: Final = ZoneInfo("America/Los_Angeles")
# Tidal gauges that are ranked all the same. The Sacramento River at Freeport carries most of the
# Delta's inflow. In 2026 its newest reading had another class than its 24-hour mean in a third of
# the hours. `scripts/fetch_flow_percentiles.py` has the same list.
RANKED_TIDAL: Final = frozenset({"11447650"})
LEAP_DAY: Final = "02-29"
DAY_BEFORE_LEAP_DAY: Final = "02-28"

Level = Literal["much_below", "below", "normal", "above", "much_above"]
Bound = Literal["", "below", "above"]
Usual = tuple[float, ...]
"""The flow at each of ``PERCENTILES`` on one day at one gauge, in cubic feet per second."""
Normals = dict[str, dict[str, Usual]]
"""The usual flows by day (``MM-DD``), then by USGS station number."""


class BadPercentilesError(ValueError):
    """The percentile file isn't the table that the script writes."""


@dataclass(frozen=True)
class Standing:
    """Where a flow stands among those of its day."""

    percentile: int
    bound: Bound
    """Which side of the percentile the flow is on, where it's outside the published ones."""
    level: Level


def to_cfs(flow_m3s: float) -> float:
    """Convert a flow from the observations file to the percentiles' unit.

    The file has cubic meters per second to six decimals, which is finer than USGS's 0.01 cubic
    feet per second. Three decimals give back the number that USGS reported.

    Args:
        flow_m3s: The flow in cubic meters per second.

    Returns:
        The flow in cubic feet per second.
    """
    return round(flow_m3s / M3_PER_FT3, 3)


def level_of(percentile: int) -> Level:
    """Name the class of a whole percentile.

    Args:
        percentile: From 0 to 100.

    Returns:
        USGS's class.
    """
    if percentile < 10:
        return "much_below"
    if percentile < 25:
        return "below"
    if percentile <= 75:
        return "normal"
    return "above" if percentile <= 90 else "much_above"


def _percentile(flow_cfs: float, usual: Usual) -> float:
    """Interpolate between the published percentiles, in line with USGS's hyswap package."""
    # A steady release can have one flow for several percentiles. The one nearest the median
    # keeps an everyday flow out of the outer classes.
    equal = [p for p, value in zip(PERCENTILES, usual, strict=True) if value == flow_cfs]
    if equal:
        return min(equal, key=lambda p: abs(p - 50))
    upper = bisect_left(usual, flow_cfs)
    if upper == 0:
        return PERCENTILES[0]
    if upper == len(usual):
        return PERCENTILES[-1]
    low, high = PERCENTILES[upper - 1], PERCENTILES[upper]
    share = (flow_cfs - usual[upper - 1]) / (usual[upper] - usual[upper - 1])
    return low + share * (high - low)


def standing(flow_cfs: float, usual: Usual) -> Standing | None:
    """Rank a flow among those of its day.

    Args:
        flow_cfs: The flow in cubic feet per second.
        usual: The day's flow at each of ``PERCENTILES``, in ascending order.

    Returns:
        Its standing, or None for water that is still, reversed, or has no number.
    """
    if not (math.isfinite(flow_cfs) and flow_cfs > 0):
        return None
    exact = _percentile(flow_cfs, usual)
    # Away from the median, so 90.3 is the 91st. The whole number then has the class that the
    # dashboard gives the exact one.
    percentile = math.ceil(exact) if exact > 50 else math.floor(exact)
    bound: Bound = "below" if flow_cfs < usual[0] else "above" if flow_cfs > usual[-1] else ""
    return Standing(percentile, bound, level_of(percentile))


def comparable(site: str, kind: object, tidal: object) -> bool:
    """Tell whether a gauge's flow says something about its river.

    A gate or a pump sets the flow of a canal, a reservoir, or a release, and the tide turns the
    flow of a tidal gauge around.

    Args:
        site: Its USGS station number.
        kind: What the gauge list says it measures.
        tidal: Whether the tide reaches it.

    Returns:
        True for a river without tides, and for the gauges in ``RANKED_TIDAL``.
    """
    return kind == "river" and (not tidal or site in RANKED_TIDAL)


def day_of(when: datetime) -> str:
    """Return a time's calendar day at the gauges, as ``MM-DD``."""
    return f"{when.astimezone(GAUGE_ZONE):%m-%d}"


def _usual(cells: Sequence[str]) -> Usual | None:
    """Read one day's flows, or None where they aren't seven rising numbers from zero up."""
    try:
        values = tuple(float(cell) for cell in cells)
    except ValueError:
        return None
    whole = len(values) == len(PERCENTILES) and all(map(math.isfinite, values))
    return values if whole and values[0] >= 0 and list(values) == sorted(values) else None


def parse_normals(lines: Iterable[Sequence[str]], days: Collection[str]) -> Normals:
    """Take some days out of the percentile table.

    Args:
        lines: The table's rows, with the header. A station has one row per percentile.
        days: The days wanted, as ``MM-DD``.

    Returns:
        The usual flows of those days. A station has no entry for a day without usable numbers.

    Raises:
        BadPercentilesError: If it isn't such a table, or lacks one of the days.
    """
    rows = iter(lines)
    header = tuple(next(rows, ()))
    if header[: len(KEY)] != KEY:
        raise BadPercentilesError(f"the header is {header[:3]}")
    missing = set(days) - set(header)
    if missing:
        raise BadPercentilesError(f"no column for {sorted(missing)}")
    stations: dict[str, dict[str, Sequence[str]]] = {}
    for row in rows:
        if len(row) != len(header):
            raise BadPercentilesError(f"a row has {len(row)} of {len(header)} columns")
        stations.setdefault(row[0], {})[row[1]] = row
    names = [str(p) for p in PERCENTILES]
    normals: Normals = {day: {} for day in days}
    for day, found in normals.items():
        column = header.index(day)
        for site, by_percentile in stations.items():
            usual = _usual([by_percentile[p][column] for p in names if p in by_percentile])
            if usual is not None:
                found[site] = usual
    return normals


def read_normals(days: Collection[str], path: Path = FILE) -> Normals:
    """Read the usual flows of some days. Blocking.

    Args:
        days: The days wanted, as ``MM-DD``.
        path: The compressed table.

    Returns:
        The usual flows of those days.

    Raises:
        OSError: If the file can't be read.
        BadPercentilesError: If it isn't the table.
    """
    try:
        with gzip.open(path) as file:
            data = file.read(MAX_TEXT_BYTES + 1)
        if len(data) > MAX_TEXT_BYTES:
            raise BadPercentilesError(f"over {MAX_TEXT_BYTES} bytes")
        return parse_normals(csv.reader(io.StringIO(data.decode("utf-8")), strict=True), days)
    except (EOFError, zlib.error, UnicodeDecodeError, csv.Error) as e:
        raise BadPercentilesError(f"not a whole compressed table: {e}") from e


def _is_current(reading: Reading, at: datetime) -> bool:
    """Tell whether a reading speaks for a time. One from after it never does."""
    return timedelta(0) <= at - reading.hour <= READING_MAX_AGE


def days_needed(readings: Mapping[str, Reading], at: datetime) -> frozenset[str]:
    """List the days whose usual flows the current readings are compared with.

    Args:
        readings: The newest reading of each station.
        at: The current time.

    Returns:
        The days, as ``MM-DD``. February 29 brings the day before, which stands in for it.
    """
    days = {day_of(r.hour) for r in readings.values() if _is_current(r, at)}
    return frozenset(days | ({DAY_BEFORE_LEAP_DAY} if LEAP_DAY in days else set()))


def _usual_on(day: str, site: str, normals: Normals) -> tuple[str, Usual] | None:
    """Find a station's usual flows. February 29 has a quarter of the years, so often none."""
    for known in (day, DAY_BEFORE_LEAP_DAY) if day == LEAP_DAY else (day,):
        usual = normals.get(known, {}).get(site)
        if usual is not None:
            return known, usual
    return None


def describe(
    sites: Iterable[Mapping[str, object]],
    readings: Mapping[str, Reading],
    normals: Normals,
    at: datetime,
) -> list[dict[str, object]]:
    """Add what each gauge measures now to the gauge list.

    Args:
        sites: The list, with ``site_no``, ``kind``, and ``tidal``.
        readings: The newest reading of each station in the last day.
        normals: The usual flows of the readings' days.
        at: The current time.

    Returns:
        The list with ``status`` R for a gauge with a reading and B for any other. A reading of the
        last 4 hours adds ``flow_m3s`` and ``flow_at``, and one that can be ranked also
        ``percentile``, ``percentile_bound``, ``flow_class``, and ``flow_day``. A tidal gauge is
        ranked by the mean of its last 24 hours, which is then in ``flow_mean_m3s``.
    """
    described: list[dict[str, object]] = []
    for site in sites:
        number = str(site["site_no"])
        reading = readings.get(number)
        entry: dict[str, object] = {**site, "status": "B" if reading is None else "R"}
        described.append(entry)
        if reading is None or not _is_current(reading, at):
            continue
        entry["flow_m3s"] = reading.flow_m3s
        entry["flow_at"] = f"{reading.hour:%Y-%m-%dT%H:%MZ}"
        known = _usual_on(day_of(reading.hour), number, normals)
        tidal = bool(site.get("tidal"))
        flow_m3s = reading.mean_m3s if tidal else reading.flow_m3s
        if known is None or flow_m3s is None or not comparable(number, site.get("kind"), tidal):
            continue
        day, usual = known
        rank = standing(to_cfs(flow_m3s), usual)
        if rank is not None:
            if tidal:
                entry["flow_mean_m3s"] = flow_m3s
            entry["percentile"] = rank.percentile
            entry["percentile_bound"] = rank.bound
            entry["flow_class"] = rank.level
            entry["flow_day"] = day
    return described
