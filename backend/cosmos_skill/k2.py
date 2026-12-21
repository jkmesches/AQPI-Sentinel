"""The station-file archive on K2, read through the storage pool.

K2 is an NFS share that can hang a call in the kernel. Every listing and read here runs on a
`StorageIO` pool with a time limit, so a stalled share fails the day with a reason instead of
stopping the backend, and ties up at most the pool's threads.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import TypeVar

from ..storage_io import StorageBusyError, StorageIO
from .his import CycleFile, cycle_of, read_station_file
from .job import ArchiveUnavailableError

T = TypeVar("T")


def list_day_folder(root: Path, day: date) -> list[str]:
    """Blocking. List the cycles of `day` that have a station file under `root`.

    Args:
        root: The archive root, holding `YYYY/MMDD/` folders.
        day: The UTC day.

    Returns:
        The cycles `YYYYMMDD_HHMM`, oldest first. Empty when the day's folder does not exist.

    Raises:
        FileNotFoundError: When `root` is not a folder, which is a share that is not mounted.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"{root} is not a folder")
    try:
        names = os.listdir(root / f"{day:%Y}" / f"{day:%m%d}")
    except FileNotFoundError:
        return []
    prefix = f"{day:%Y%m%d}_"
    cycles = (cycle_of(name) for name in names)
    return sorted(c for c in cycles if c is not None and c.startswith(prefix))


class K2StationFiles:
    """Station files under `root/YYYY/MMDD/forecast_<cycle>_his.nc`.

    Args:
        root: The archive root.
        pool: The pool the blocking calls run on.
        timeout_s: Seconds one listing or read may take, above 0.
        max_abs_m: The largest believable water level in meters.

    Raises:
        ValueError: For a timeout or limit of 0 or less.
    """

    def __init__(self, root: Path, pool: StorageIO, timeout_s: float, max_abs_m: float) -> None:
        if timeout_s <= 0 or max_abs_m <= 0:
            raise ValueError("timeout_s and max_abs_m must be above 0")
        self._root = root
        self._pool = pool
        self._timeout_s = timeout_s
        self._max_abs_m = max_abs_m

    async def list_cycles(self, day: date) -> list[str]:
        """Return the cycles of a UTC day that have a file, oldest first.

        Raises:
            ArchiveUnavailableError: When K2 is not mounted, hangs, is busy, or fails the read.
        """
        return await self._call(list_day_folder, self._root, day)

    async def read(self, cycle: str) -> CycleFile:
        """Return one cycle's file.

        Raises:
            HisFileError: When the file is missing, truncated or malformed.
            ArchiveUnavailableError: When K2 hangs or is busy.
        """
        path = self._root / cycle[:4] / cycle[4:8] / f"forecast_{cycle}_his.nc"
        return await self._call(read_station_file, path, self._max_abs_m)

    async def _call(self, fn: Callable[..., T], *args: object) -> T:
        """Run a blocking call on the pool, turning a stalled or failing share into one error."""
        try:
            return await self._pool.run(fn, *args, timeout_s=self._timeout_s)
        except (TimeoutError, StorageBusyError) as err:
            raise ArchiveUnavailableError(f"K2 did not answer in {self._timeout_s:g} s") from err
        except OSError as err:
            raise ArchiveUnavailableError(str(err)) from err
