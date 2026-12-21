"""The station-file archive on K2, read through child processes.

K2 is an NFS share that can hang a call in the kernel, and a damaged station file can crash
libnetcdf. Each listing and each read runs in a child (`his_child.py`) that can be killed, so a
hung share fails the day with a reason, a damaged file is set aside, and neither one holds a
thread of the backend or ends it.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from datetime import date
from pathlib import Path
from typing import Final

from .child import ChildResult, ChildRunner, ChildStuckError
from .his import CycleFile, HisFileError, from_json
from .his_child import EXIT_BAD_FILE, EXIT_NO_ARCHIVE
from .job import ArchiveUnavailableError

_CHILD_MODULE: Final = "backend.cosmos_skill.his_child"
_PROJECT_ROOT: Final = Path(__file__).resolve().parents[2]
# A real file is about 0.2 MB in this encoding.
_MAX_OUTPUT_BYTES: Final = 8 * 1024 * 1024
# The child parses files from outside, so the backend's secrets stay out of its memory. It runs
# as the same user, so this is no barrier to code that takes the child over.
_KEPT_ENV: Final = ("PATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL", "TZ")


class ReaderError(RuntimeError):
    """A child that ended for a reason that is neither the file's nor the share's."""


class K2StationFiles:
    """Station files under `root/YYYY/MMDD/forecast_<cycle>_his.nc`.

    Args:
        root: The archive root.
        timeout_s: Seconds one listing or read may take, above 0.
        max_abs_m: The largest believable water level in meters.

    Raises:
        ValueError: For a timeout or limit of 0 or less.
    """

    def __init__(self, root: Path, timeout_s: float, max_abs_m: float) -> None:
        if timeout_s <= 0 or max_abs_m <= 0:
            raise ValueError("timeout_s and max_abs_m must be above 0")
        self._root = root
        self._timeout_s = timeout_s
        self._max_abs_m = max_abs_m
        self._runner = ChildRunner(timeout_s, _MAX_OUTPUT_BYTES, _PROJECT_ROOT, _child_env())

    async def list_cycles(self, day: date) -> list[str]:
        """Return the cycles of a UTC day that have a file, oldest first.

        Raises:
            ArchiveUnavailableError: When K2 is not mounted, hangs, or fails the listing.
            ReaderError: When the child cannot run.
        """
        result = await self._run("list", str(self._root), day.isoformat())
        if result.returncode != 0:
            raise ReaderError(f"the listing process failed: {_last_line(result)}")
        cycles: list[str] = json.loads(result.stdout)
        return cycles

    async def read(self, cycle: str) -> CycleFile:
        """Return one cycle's file.

        Args:
            cycle: A cycle `YYYYMMDD_HHMM` from `list_cycles`.

        Raises:
            HisFileError: When the file is missing, truncated or malformed, or reading it
                crashes the child or takes too much memory or CPU time.
            ArchiveUnavailableError: When K2 hangs.
            ReaderError: When the child cannot run.
        """
        path = self._root / cycle[:4] / cycle[4:8] / f"forecast_{cycle}_his.nc"
        result = await self._run("read", str(path), repr(self._max_abs_m))
        if result.returncode == EXIT_BAD_FILE:
            raise HisFileError(_last_line(result))
        if result.returncode < 0:
            raise HisFileError(f"{path.name} ended its reader with {_signal_name(result)}")
        if result.returncode != 0:
            raise ReaderError(f"the station-file reader failed: {_last_line(result)}")
        if result.truncated:
            raise HisFileError(f"{path.name} holds more than a station file's data")
        return from_json(cycle, result.stdout)

    async def _run(self, mode: str, target: str, option: str) -> ChildResult:
        """Run one child, turning a hung or missing share into ArchiveUnavailableError."""
        command = (sys.executable, "-s", "-m", _CHILD_MODULE, mode, target, option)
        try:
            result = await self._runner.run(command)
        except TimeoutError as err:
            raise ArchiveUnavailableError(f"K2 did not answer in {self._timeout_s:g} s") from err
        except ChildStuckError as err:
            raise ArchiveUnavailableError("an earlier read of K2 is still hung") from err
        if result.returncode == EXIT_NO_ARCHIVE:
            raise ArchiveUnavailableError(_last_line(result))
        return result


def _child_env() -> dict[str, str]:
    """Return the child's environment. One BLAS thread keeps its address space small."""
    kept = {name: os.environ[name] for name in _KEPT_ENV if name in os.environ}
    return {**kept, "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def _last_line(result: ChildResult) -> str:
    """Return the last line of the child's stderr, which names the error in a traceback too."""
    lines = result.stderr.decode(errors="replace").strip().splitlines()
    return lines[-1] if lines else f"exit code {result.returncode}"


def _signal_name(result: ChildResult) -> str:
    number = -result.returncode
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"
