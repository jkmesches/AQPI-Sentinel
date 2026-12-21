"""Child process that lists the station-file archive or reads one station file.

    python -m backend.cosmos_skill.his_child list ROOT YYYY-MM-DD
    python -m backend.cosmos_skill.his_child read FILE MAX_ABS_M

libnetcdf trusts the sizes in a file's header, so one damaged byte can crash the process or make
it ask for gigabytes, and a call on a hung share never returns. A child contains all three. It
prints its result as JSON, or exits with a code below and one line on stderr. `k2.py` runs it.
"""

from __future__ import annotations

import json
import resource
import signal
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Final

from .his import HisFileError, describe_error, list_day_folder, read_station_file, to_json

EXIT_BAD_FILE: Final = 3
EXIT_NO_ARCHIVE: Final = 4
# A real 1 MB station file peaks at 133 MB of address space and takes 0.3 s in all, start-up
# included. A hung share uses no CPU time, so running out of it means a damaged file.
MEMORY_LIMIT_BYTES: Final = 1 << 30
CPU_LIMIT_S: Final = 10
# Past the parent's own limit (COSMOS_SKILL_FILE_TIMEOUT_S), so it ends only a child whose
# parent died before it could kill it.
ORPHAN_LIMIT_S: Final = 180


def limit_resources() -> None:
    """Cap this process's memory, CPU time and lifetime, and turn off core dumps."""
    _ = signal.alarm(ORPHAN_LIMIT_S)
    _lower(resource.RLIMIT_AS, MEMORY_LIMIT_BYTES)
    _lower(resource.RLIMIT_CPU, CPU_LIMIT_S)
    _lower(resource.RLIMIT_CORE, 0)


def _lower(kind: int, limit: int) -> None:
    """Set both limits of `kind`, keeping a hard limit that is already lower."""
    _, hard = resource.getrlimit(kind)
    value = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
    resource.setrlimit(kind, (value, value))


def main(argv: Sequence[str]) -> int:
    """Run one listing or read and print its result.

    Args:
        argv: The mode and its two arguments, as in the module docstring.

    Returns:
        0, `EXIT_BAD_FILE` for a file that cannot be used, or `EXIT_NO_ARCHIVE` when the
        archive cannot be listed.

    Raises:
        ValueError: For an unknown mode or a malformed argument.
    """
    mode, target, option = argv
    try:
        if mode == "list":
            body = json.dumps(list_day_folder(Path(target), date.fromisoformat(option))).encode()
        elif mode == "read":
            body = to_json(read_station_file(Path(target), float(option)))
        else:
            raise ValueError(f"unknown mode {mode!r}")
    except HisFileError as err:
        return _fail(EXIT_BAD_FILE, str(err))
    except MemoryError:
        return _fail(EXIT_BAD_FILE, f"{Path(target).name} needs too much memory")
    except OSError as err:
        return _fail(EXIT_NO_ARCHIVE, describe_error(err))
    _ = sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
    return 0


def _fail(code: int, message: str) -> int:
    print(message, file=sys.stderr)
    return code


if __name__ == "__main__":
    limit_resources()
    sys.exit(main(sys.argv[1:]))
