"""Read the stream-flow files behind the map's gauge charts and their two checks.

Two producers write one CSV each into the archive, with one column per hour, named in UTC like
``2027-01-01-0600``:

* The National Water Model forecast, one row per COMID (river reach), and one file per model run
  with the next 18 hours. It appears about 166 minutes after the run's hour, so the newest two or
  three hours never have a file.
* The USGS observations, one row per station, and one file per UTC day, rewritten at about 20 past
  each hour. It holds that day and the day before, and an empty cell means no reading. The newest
  hour is empty for about a fifth of the stations that report.

Both hold cubic meters per second. USGS reports cubic feet per second, and the job that writes the
observations multiplies them by 0.028316846592.

The forecast is written in place, so a reader can find half of one. See ``newest_forecast``. The
observations are written beside the old file and swapped in whole.
"""

from __future__ import annotations

import csv
import errno
import io
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, TypeVar

from .config import SETTINGS, STREAM_FORECAST_FILE, STREAM_MIN_REACHES, STREAM_OBSERVED_FILE
from .storage_io import StorageBusyError, StorageIO

FS_TIMEOUT_S: Final = 5.0
# Both files are under 200 KB.
MAX_BYTES: Final = 8 * 1024 * 1024
HOUR_FORMAT: Final = "%Y-%m-%d-%H%M"
# The columns before the hours. The first one names the row.
FORECAST_KEY: Final = ("COMID",)
OBSERVED_KEY: Final = ("SiteNo", "COMID")
# In 60 days to 2027-01-01 the newest run was at most 286 minutes old, so 6 hours back finds it.
FORECAST_LOOKBACK_H: Final = 6
# A forecast file younger than this may still be being written.
SETTLE_S: Final = 60.0
NO_VALUE: Final = -999999.0
# The Amazon, the largest river, carries about 200,000 m³/s.
MAX_FLOW_M3S: Final = 1_000_000.0
OBSERVED_WINDOW: Final = timedelta(hours=24)
# The tide averages out over a day. At Freeport in 2026, two missing hours moved the mean by up to 9
# percentiles and four by up to 17.
MEAN_MIN_READINGS: Final = 22

# A dead mount holds each reading thread until it answers. The map's requests need no login, so they
# get a few threads of their own, and the checks have theirs so that requests can't crowd them out.
# The gauge list has one too, since a busy chart pool would leave it with the wrong gauges live.
CHART_IO: Final = StorageIO(workers=4, max_in_flight=16)
LIST_IO: Final = StorageIO(workers=1, max_in_flight=1)
CHECK_IO: Final = StorageIO(workers=2, max_in_flight=2)

Reply = dict[str, object]
T = TypeVar("T")


class BadStreamFileError(ValueError):
    """The file isn't a whole table of rows and hours."""


@dataclass(frozen=True)
class FlowTable:
    """One file: its hours, the cells by reach or station, and when it was last written."""

    hours: tuple[str, ...]
    rows: dict[str, tuple[str, ...]]
    written: datetime


@dataclass(frozen=True)
class Reading:
    """One flow that a gauge measured."""

    hour: datetime
    flow_m3s: float
    """In cubic meters per second. Negative where the tide runs upstream."""
    mean_m3s: float | None = None
    """The mean of the 24 hours that end with it. None with under ``MEAN_MIN_READINGS``."""


@dataclass(frozen=True)
class Forecast:
    """The table of one model run."""

    run: datetime
    table: FlowTable


def available() -> bool:
    """Tell whether this deployment can read the stream files from the archive."""
    return bool(SETTINGS.backend_root and STREAM_FORECAST_FILE and STREAM_OBSERVED_FILE)


def _path(template: str, when: datetime) -> str:
    root = SETTINGS.backend_root
    if root is None:
        raise RuntimeError("no backend mount is configured")
    return os.path.join(str(root), when.astimezone(UTC).strftime(template))


def forecast_path(run: datetime) -> str:
    """Return the path of one model run's file."""
    return _path(STREAM_FORECAST_FILE, run)


def observed_path(day: datetime) -> str:
    """Return the path of one UTC day's observations."""
    return _path(STREAM_OBSERVED_FILE, day)


def parse_table(text: str, written: datetime, key: tuple[str, ...]) -> FlowTable:
    """Parse one stream file.

    Args:
        text: The whole file.
        written: When it was last written.
        key: The columns before the hours. The first one names the row.

    Returns:
        The table. Where a name repeats, its first row stands.

    Raises:
        BadStreamFileError: If the file is cut short or isn't such a table.
    """
    if not text.endswith("\n"):
        raise BadStreamFileError("the last line is cut short")
    try:
        lines = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as e:
        raise BadStreamFileError(f"not a CSV file: {e}") from e
    skip = len(key)
    if len(lines) < 2 or tuple(lines[0][:skip]) != key or len(lines[0]) <= skip:
        raise BadStreamFileError(f"no table by {key[0]} and hour")
    width = len(lines[0])
    rows: dict[str, tuple[str, ...]] = {}
    for number, line in enumerate(lines[1:], start=2):
        if len(line) != width:
            raise BadStreamFileError(f"line {number} has {len(line)} of {width} columns")
        _ = rows.setdefault(line[0], tuple(line[skip:]))
    return FlowTable(tuple(lines[0][skip:]), rows, written)


def _retry_stale(read: Callable[[str], T], path: str) -> T:
    """Read a file, once more if the producer replaced it during the first read."""
    try:
        return read(path)
    except OSError as e:
        if e.errno != errno.ESTALE:
            raise
        return read(path)


def _read(path: str, key: tuple[str, ...]) -> FlowTable:
    with open(path, "rb") as file:
        written = datetime.fromtimestamp(os.fstat(file.fileno()).st_mtime, UTC)
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise BadStreamFileError(f"larger than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise BadStreamFileError("not a text file") from e
    return parse_table(text, written, key)


async def _bounded(pool: StorageIO, read: Callable[..., T], *args: object) -> T:
    try:
        return await pool.run(read, *args, timeout_s=FS_TIMEOUT_S)
    except StorageBusyError as e:
        raise TimeoutError("earlier reads are still waiting for the archive") from e


def _has_values(cells: tuple[str, ...]) -> bool:
    return any(has_reading(cell) for cell in cells)


def _read_forecast(path: str) -> FlowTable:
    table = _read(path, FORECAST_KEY)
    count = sum(map(_has_values, table.rows.values()))
    if count < STREAM_MIN_REACHES:
        raise BadStreamFileError(f"values for only {count} reaches")
    return table


def _read_observed(path: str) -> FlowTable:
    return _read(path, OBSERVED_KEY)


def _newest_forecast(at: datetime, now: datetime, lookback_h: int) -> Forecast:
    hour = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    problem: BadStreamFileError | None = None
    for back in range(lookback_h + 1):
        run = hour - timedelta(hours=back)
        try:
            table = _retry_stale(_read_forecast, forecast_path(run))
        except FileNotFoundError:
            continue
        except BadStreamFileError as e:
            problem = problem or e
            continue
        if (now - table.written).total_seconds() < SETTLE_S:
            continue
        return Forecast(run, table)
    if problem is not None:
        raise problem
    raise FileNotFoundError(f"no forecast in the {lookback_h} hours to {hour:%Y-%m-%d %H}Z")


async def newest_forecast(
    at: datetime, now: datetime, lookback_h: int, pool: StorageIO
) -> Forecast:
    """Read the newest whole forecast at or before an hour.

    A file is passed over for the run before it while it is incomplete or under a minute old.
    The age matters because a file cut off at the end of a line can look whole.

    Args:
        at: The hour to start from.
        now: The current time.
        lookback_h: How many hours to go back.
        pool: The threads to read on.

    Returns:
        The forecast.

    Raises:
        FileNotFoundError: If there is no file in those hours.
        BadStreamFileError: If there are files, and none is whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    return await _bounded(pool, _newest_forecast, at, now, lookback_h)


def _newest_observed(at: datetime) -> FlowTable:
    try:
        return _retry_stale(_read_observed, observed_path(at))
    except FileNotFoundError:
        # A new day's file appears at about 00:20Z.
        return _retry_stale(_read_observed, observed_path(at - timedelta(days=1)))


async def newest_observed(at: datetime, pool: StorageIO) -> FlowTable:
    """Read the observations for a time's UTC day, or for the day before if it has none yet.

    Args:
        at: The time.
        pool: The threads to read on.

    Returns:
        The table.

    Raises:
        FileNotFoundError: If neither day has a file.
        BadStreamFileError: If the file isn't whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    return await _bounded(pool, _newest_observed, at)


def hour_of(column: str) -> datetime | None:
    """Return the UTC hour that a column names, or None for anything else."""
    try:
        return datetime.strptime(column, HOUR_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def has_reading(cell: str) -> bool:
    """Tell whether a cell holds a reading.

    USGS writes -999999 for no value, and words such as ``Ice`` for a gauge that can't measure.
    """
    # Python also reads "1_000" and the digits of other scripts as numbers.
    if not cell.isascii() or "_" in cell:
        return False
    try:
        value = float(cell)
    except ValueError:
        return False
    return abs(value) < MAX_FLOW_M3S and value != NO_VALUE


def _no_series(key: tuple[str, ...], name: str, status: str) -> Reply:
    return {"headers": [key[0]], "values": [name], "status": status}


def _last_day(table: FlowTable, at: datetime) -> list[int]:
    """List the table's columns in the 24 hours to a time."""
    return [
        index
        for index, column in enumerate(table.hours)
        if (hour := hour_of(column)) is not None and at - OBSERVED_WINDOW <= hour <= at
    ]


async def forecast_reply(comid: str, at: datetime, now: datetime) -> Reply:
    """Answer the map's request for one reach's forecast.

    Args:
        comid: The reach.
        at: The hour asked for. The newest run at or before it is used.
        now: The current time.

    Returns:
        ``headers`` and ``values`` with the COMID first, and ``init_hour``, the run that was used.
        Without a series, only the COMID and a ``status``.

    Raises:
        BadStreamFileError: If no file is whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    try:
        forecast = await newest_forecast(at, now, FORECAST_LOOKBACK_H, CHART_IO)
    except FileNotFoundError:
        return _no_series(FORECAST_KEY, comid, "unavailable")
    cells = forecast.table.rows.get(comid)
    if cells is None:
        return _no_series(FORECAST_KEY, comid, "no_reach")
    return {
        "headers": ["COMID", *forecast.table.hours],
        "values": [comid, *(cell if has_reading(cell) else "" for cell in cells)],
        "init_hour": f"{forecast.run:%Y%m%d_%H}",
    }


async def observed_reply(site_no: str, at: datetime) -> Reply:
    """Answer the map's request for one station's observations over the 24 hours to a time.

    Args:
        site_no: The USGS station number.
        at: The end of the window.

    Returns:
        ``headers`` and ``values`` with the station number first, and a ``status``: ``ok``,
        ``no_observations`` for a gauge that reported nothing, ``no_gauge`` for a station that
        isn't in the file, or ``unavailable`` when there is no file for those hours.

    Raises:
        BadStreamFileError: If the file isn't whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    try:
        table = await newest_observed(at, CHART_IO)
    except FileNotFoundError:
        return _no_series(OBSERVED_KEY, site_no, "unavailable")
    cells = table.rows.get(site_no)
    if cells is None:
        return _no_series(OBSERVED_KEY, site_no, "no_gauge")
    shown = _last_day(table, at)
    if not shown:
        return _no_series(OBSERVED_KEY, site_no, "unavailable")
    return {
        "headers": [OBSERVED_KEY[0], *(table.hours[i] for i in shown)],
        "values": [site_no, *(cells[i] if has_reading(cells[i]) else "" for i in shown)],
        "status": "ok" if any(has_reading(cells[i]) for i in shown) else "no_observations",
    }


async def latest_readings(at: datetime) -> dict[str, Reading]:
    """Find each station's newest reading in the 24 hours to a time.

    Args:
        at: The time.

    Returns:
        The readings by USGS station number. A station without one isn't there.

    Raises:
        FileNotFoundError: If there is no file for those hours.
        BadStreamFileError: If the file isn't whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    table = await newest_observed(at, LIST_IO)
    shown = [(hour, i) for i in _last_day(table, at) if (hour := hour_of(table.hours[i]))]
    newest_first = sorted(shown, reverse=True)
    columns = [(hour, i) for i, name in enumerate(table.hours) if (hour := hour_of(name))]
    return {
        site: reading
        for site, cells in table.rows.items()
        if (reading := _newest_reading(cells, newest_first, columns)) is not None
    }


def _newest_reading(
    cells: tuple[str, ...],
    newest_first: list[tuple[datetime, int]],
    columns: list[tuple[datetime, int]],
) -> Reading | None:
    for hour, index in newest_first:
        if has_reading(cells[index]):
            return Reading(hour, float(cells[index]), _day_mean(cells, columns, hour))
    return None


def _day_mean(
    cells: tuple[str, ...], columns: list[tuple[datetime, int]], end: datetime
) -> float | None:
    """Average the readings of the 24 hours that end with an hour."""
    flows = [
        float(cells[index])
        for hour, index in columns
        if end - OBSERVED_WINDOW < hour <= end and has_reading(cells[index])
    ]
    return sum(flows) / len(flows) if len(flows) >= MEAN_MIN_READINGS else None


def reporting(table: FlowTable, hours: int) -> int:
    """Count the gauges with a reading in the last hours before the file was written.

    Args:
        table: The observations.
        hours: How many hours to look at.

    Returns:
        The number of gauges.
    """
    start = table.written - timedelta(hours=hours)
    recent = [
        index
        for index, column in enumerate(table.hours)
        if (hour := hour_of(column)) is not None and start < hour <= table.written
    ]
    return sum(any(has_reading(cells[i]) for i in recent) for cells in table.rows.values())
