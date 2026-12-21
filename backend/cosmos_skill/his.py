"""List and read CoSMoS station files, `forecast_<YYYYMMDD_HHMM>_his.nc`.

A file holds the forecast water level at each named station over the cycle. The functions that
touch the disk block, and libnetcdf can crash the process on a damaged file, so Sentinel calls
them in a child process (`his_child.py`) that hands its result back as JSON. netCDF4 is imported
on first use, so the backend itself never loads it.
"""

from __future__ import annotations

import errno
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import numpy as np

from .scoring import FloatArray, IntArray

NAME_RE: Final = re.compile(r"^forecast_(\d{8})_(\d{4})_his\.nc$")
# One output step. The 136 station files of 2026-11-22 to 11-28 all start at the cycle itself.
_MAX_START_OFFSET_MIN: Final = 10
_MAX_SPAN_MIN: Final = 3 * 24 * 60


class HisFileError(ValueError):
    """A station file that is missing, truncated or not shaped like a CoSMoS station file."""


@dataclass(frozen=True)
class CycleFile:
    """One cycle's station file."""

    cycle: str
    cycle_minute: int
    minutes: IntArray
    names: tuple[str, ...]
    level: FloatArray

    def column(self, name: str) -> int | None:
        """Return the column of a station, or None when the file does not hold it."""
        return self.names.index(name) if name in self.names else None


def cycle_of(file_name: str) -> str | None:
    """Return the cycle `YYYYMMDD_HHMM` a station file's name carries, or None.

    Args:
        file_name: A bare file name.

    Returns:
        The cycle when the name is `forecast_<YYYYMMDD_HHMM>_his.nc` with a real date and
        time, else None.
    """
    match = NAME_RE.match(file_name)
    if match is None:
        return None
    cycle = f"{match.group(1)}_{match.group(2)}"
    try:
        _ = cycle_minute(cycle)
    except ValueError:
        return None
    return cycle


def cycle_minute(cycle: str) -> int:
    """Return the Unix minute of a cycle `YYYYMMDD_HHMM` read as UTC.

    Args:
        cycle: A cycle from `cycle_of`.

    Returns:
        Minutes since the Unix epoch.

    Raises:
        ValueError: When `cycle` is not `YYYYMMDD_HHMM`.
    """
    start = datetime.strptime(cycle, "%Y%m%d_%H%M").replace(tzinfo=UTC)
    return int(start.timestamp()) // 60


def list_day_folder(root: Path, day: date) -> list[str]:
    """List the cycles of `day` that have a station file under `root`.

    Args:
        root: The archive root, holding `YYYY/MMDD/` folders.
        day: The UTC day.

    Returns:
        The cycles `YYYYMMDD_HHMM`, oldest first. Empty when the day's folder does not exist.

    Raises:
        OSError: When `root` is not a folder, which is a share that is not mounted, or the
            listing fails.
    """
    if not root.is_dir():
        raise NotADirectoryError(errno.ENOTDIR, "the station-file archive is not mounted")
    try:
        names = os.listdir(root / f"{day:%Y}" / f"{day:%m%d}")
    except FileNotFoundError:
        return []
    prefix = f"{day:%Y%m%d}_"
    cycles = (cycle_of(name) for name in names)
    return sorted(c for c in cycles if c is not None and c.startswith(prefix))


def describe_error(err: BaseException) -> str:
    """Return an error's text without the file path an OSError carries.

    The text ends up in a day's `reason`, which the API serves without a login.

    Args:
        err: The error.

    Returns:
        The system's message for an OSError, else the error's own text, or its type when it
        has none.
    """
    if isinstance(err, OSError) and err.strerror:
        return err.strerror
    return str(err) or type(err).__name__


def read_station_file(path: Path, max_abs_m: float) -> CycleFile:
    """Read a station file's time axis, station names and water levels.

    Fill values (the file's `_FillValue`, NaN, and anything beyond `max_abs_m`) come back
    as NaN. A file cut short reads as zeros past the cut, so one whose time axis does not
    increase is refused.

    Args:
        path: A file named `forecast_<cycle>_his.nc`.
        max_abs_m: The largest believable water level in meters, above 0.

    Returns:
        The cycle, its Unix minutes per step, the station names, and the levels as a
        (step, station) array in meters.

    Raises:
        HisFileError: When the name is not a station file's, the file cannot be read, a
            variable is missing, the shapes disagree, or the time axis does not increase.
    """
    if max_abs_m <= 0:
        raise ValueError(f"max_abs_m must be above 0, got {max_abs_m}")
    cycle = cycle_of(path.name)
    if cycle is None:
        raise HisFileError(f"{path.name} is not a station file name")
    try:
        minutes, names, level = _read_arrays(path)
    except (
        OSError,
        RuntimeError,
        KeyError,
        IndexError,
        ValueError,
        OverflowError,
        AttributeError,
        TypeError,
        MemoryError,
    ) as err:
        raise HisFileError(f"{path.name} cannot be read: {describe_error(err)}") from err
    _check_shapes(path.name, minutes, names, level)
    _check_time_span(path.name, minutes, cycle_minute(cycle))
    with np.errstate(invalid="ignore"):
        level[~(np.abs(level) <= max_abs_m)] = np.nan
    return CycleFile(cycle, cycle_minute(cycle), minutes, names, level)


def _read_arrays(path: Path) -> tuple[IntArray, tuple[str, ...], FloatArray]:
    """Read the three variables with netCDF4, as cosmos-skill does."""
    import netCDF4  # noqa: PLC0415  loaded on first use

    with netCDF4.Dataset(path) as data:
        times = data.variables["time"]
        raw_times = np.ma.filled(times[:].astype(np.float64), np.nan)
        if raw_times.ndim != 1 or raw_times.size < 2 or not np.all(np.diff(raw_times) > 0):
            raise ValueError("the time axis is empty, short, or does not increase")
        stamps = netCDF4.num2date(times[:], times.units, only_use_cftime_datetimes=False)
        minutes = np.array(
            [int(s.replace(tzinfo=UTC).timestamp()) // 60 for s in stamps], dtype=np.int64
        )
        raw = np.ma.asarray(data.variables["station_name"][...])
        names = tuple(b"".join(row.compressed()).decode().strip() for row in raw)
        water = data.variables["waterlevel"]
        if water.units != "m":
            raise ValueError("the water level is not in meters")
        level = np.ma.filled(water[...].astype(np.float64), np.nan)
    return minutes, names, np.asarray(level, dtype=np.float64)


def _check_time_span(file_name: str, minutes: IntArray, start_minute: int) -> None:
    """Raise HisFileError when the time axis is not a forecast from the named cycle.

    A wrong time origin would otherwise shift the lead times and stretch the NOAA date range the
    day asks for.
    """
    offset = abs(int(minutes[0]) - start_minute)
    if offset > _MAX_START_OFFSET_MIN or int(minutes[-1] - minutes[0]) > _MAX_SPAN_MIN:
        raise HisFileError(f"{file_name}: the time axis does not belong to the named cycle")


def _check_shapes(
    file_name: str, minutes: IntArray, names: tuple[str, ...], level: FloatArray
) -> None:
    """Raise HisFileError unless the level array is (step, station)."""
    if level.shape != (minutes.size, len(names)):
        raise HisFileError(
            f"{file_name}: waterlevel is {level.shape}, expected "
            f"({minutes.size}, {len(names)}) for the time axis and station names"
        )
    if not bool(np.all(np.diff(minutes) > 0)):
        raise HisFileError(f"{file_name}: the time axis does not increase by whole minutes")


def to_json(file: CycleFile) -> bytes:
    """Encode a file's arrays for `from_json`. Floats keep their exact value, NaN included.

    Args:
        file: The file.

    Returns:
        A JSON object with `minutes`, `names` and `level`.
    """
    doc = {
        "minutes": file.minutes.tolist(),
        "names": list(file.names),
        "level": file.level.tolist(),
    }
    return json.dumps(doc).encode()


def from_json(cycle: str, body: bytes) -> CycleFile:
    """Decode what `to_json` wrote.

    Args:
        cycle: The cycle `YYYYMMDD_HHMM` the file belongs to.
        body: The encoded arrays.

    Returns:
        The file.

    Raises:
        HisFileError: When `body` is not the encoding of a station file.
    """
    try:
        doc = json.loads(body)
        minutes = np.array(doc["minutes"], dtype=np.int64)
        names = tuple(str(n) for n in doc["names"])
        level = np.array(doc["level"], dtype=np.float64)
    except (ValueError, KeyError, TypeError, OverflowError) as err:
        raise HisFileError(f"{cycle}: the reader sent damaged data: {err}") from err
    _check_shapes(cycle, minutes, names, level)
    return CycleFile(cycle, cycle_minute(cycle), minutes, names, level)
