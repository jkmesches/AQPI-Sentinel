"""Read the stream-flow files behind the map's gauge charts and their two checks.

Two producers write one CSV each into the archive, with a COMID (river reach) column and then one
column per hour, named in UTC like ``2027-01-01-0600``:

* The National Water Model forecast, one file per model run with the next 18 hours. It appears about
  166 minutes after the run's hour, so the newest two or three hours never have a file.
* The USGS observations, one file per UTC day, rewritten each hour. It holds that day and the day
  before, and an empty cell means no reading.

The forecast is written in place, so a reader can find half of one. See ``newest_forecast``.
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
# In 60 days to 2027-01-01 the newest run was at most 286 minutes old, so 6 hours back finds it.
FORECAST_LOOKBACK_H: Final = 6
# A forecast file younger than this may still be being written.
SETTLE_S: Final = 60.0
OBSERVED_WINDOW: Final = timedelta(hours=24)

# A dead mount holds each reading thread until it answers. The map's requests need no login, so they
# get a few threads of their own, and the checks have theirs so that requests can't crowd them out.
CHART_IO: Final = StorageIO(workers=4, max_in_flight=16)
CHECK_IO: Final = StorageIO(workers=2, max_in_flight=2)

Reply = dict[str, object]
T = TypeVar("T")


class BadStreamFileError(ValueError):
    """The file isn't a whole table of reaches and hours."""


@dataclass(frozen=True)
class FlowTable:
    """One file: its hours, each reach's cells, and when it was last written."""

    hours: tuple[str, ...]
    reaches: dict[str, tuple[str, ...]]
    written: datetime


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


def parse_table(text: str, written: datetime) -> FlowTable:
    """Parse one stream file.

    Args:
        text: The whole file.
        written: When it was last written.

    Returns:
        The table. Where several gauges share a reach, the first row stands for it.

    Raises:
        BadStreamFileError: If the file is cut short or isn't such a table.
    """
    if not text.endswith("\n"):
        raise BadStreamFileError("the last line is cut short")
    try:
        rows = list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as e:
        raise BadStreamFileError(f"not a CSV file: {e}") from e
    if len(rows) < 2 or rows[0][:1] != ["COMID"] or len(rows[0]) < 2:
        raise BadStreamFileError("no table of reaches and hours")
    width = len(rows[0])
    reaches: dict[str, tuple[str, ...]] = {}
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != width:
            raise BadStreamFileError(f"line {number} has {len(row)} of {width} columns")
        _ = reaches.setdefault(row[0], tuple(row[1:]))
    return FlowTable(tuple(rows[0][1:]), reaches, written)


def _retry_stale(read: Callable[[str], T], path: str) -> T:
    """Read a file, once more if the producer replaced it during the first read."""
    try:
        return read(path)
    except OSError as e:
        if e.errno != errno.ESTALE:
            raise
        return read(path)


def _read(path: str) -> FlowTable:
    with open(path, "rb") as file:
        written = datetime.fromtimestamp(os.fstat(file.fileno()).st_mtime, UTC)
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise BadStreamFileError(f"larger than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise BadStreamFileError("not a text file") from e
    return parse_table(text, written)


async def _bounded(pool: StorageIO, read: Callable[..., T], *args: object) -> T:
    try:
        return await pool.run(read, *args, timeout_s=FS_TIMEOUT_S)
    except StorageBusyError as e:
        raise TimeoutError("earlier reads are still waiting for the archive") from e


def _has_values(cells: tuple[str, ...]) -> bool:
    return any(has_reading(cell) for cell in cells)


def _read_forecast(path: str) -> FlowTable:
    table = _read(path)
    count = sum(map(_has_values, table.reaches.values()))
    if count < STREAM_MIN_REACHES:
        raise BadStreamFileError(f"values for only {count} reaches")
    return table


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
        return _retry_stale(_read, observed_path(at))
    except FileNotFoundError:
        # A new day's file appears at about 00:15Z.
        return _retry_stale(_read, observed_path(at - timedelta(days=1)))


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
    """Tell whether a cell holds a reading."""
    return cell.strip().lower() not in ("", "nan")


def _no_series(comid: str, status: str) -> Reply:
    return {"headers": ["COMID"], "values": [comid], "status": status}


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
        return _no_series(comid, "unavailable")
    cells = forecast.table.reaches.get(comid)
    if cells is None:
        return _no_series(comid, "no_reach")
    return {
        "headers": ["COMID", *forecast.table.hours],
        "values": [comid, *cells],
        "init_hour": f"{forecast.run:%Y%m%d_%H}",
    }


async def observed_reply(comid: str, at: datetime) -> Reply:
    """Answer the map's request for one reach's observations over the 24 hours to a time.

    Args:
        comid: The reach.
        at: The end of the window.

    Returns:
        ``headers`` and ``values`` with the COMID first, and a ``status``: ``ok``,
        ``no_observations`` for a gauge that reported nothing, ``no_gauge`` for a reach without
        one, or ``unavailable`` when there is no file for those hours.

    Raises:
        BadStreamFileError: If the file isn't whole.
        OSError: If the archive can't be read.
        TimeoutError: If the archive doesn't answer.
    """
    try:
        table = await newest_observed(at, CHART_IO)
    except FileNotFoundError:
        return _no_series(comid, "unavailable")
    cells = table.reaches.get(comid)
    if cells is None:
        return _no_series(comid, "no_gauge")
    shown = [
        (column, cell)
        for column, cell in zip(table.hours, cells, strict=True)
        if (hour := hour_of(column)) is not None and at - OBSERVED_WINDOW <= hour <= at
    ]
    if not shown:
        return _no_series(comid, "unavailable")
    return {
        "headers": ["COMID", *(column for column, _cell in shown)],
        "values": [comid, *(cell for _column, cell in shown)],
        "status": "ok" if any(has_reading(cell) for _c, cell in shown) else "no_observations",
    }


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
    return sum(any(has_reading(cells[i]) for i in recent) for cells in table.reaches.values())
