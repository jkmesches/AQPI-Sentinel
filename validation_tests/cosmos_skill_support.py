"""Shared helpers for the CoSMoS skill score tests: fixtures, a fake NOAA, synthetic station files.

The fixtures under `validation_tests/fixtures/cosmos_skill/` are real station files, cut down to
the CO-OPS stations, and real CO-OPS replies, both from the `cosmos-skill` tool's cache.
`expected.json` holds what `skill.py` computes from them (see `make_fixtures.py`).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import netCDF4
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "validation_tests" / "fixtures" / "cosmos_skill"
HIS_FIXTURES = FIXTURES / "his"
GAUGES = ("9414290", "9414523", "9414750", "9414863", "9415020", "9415102", "9415144")
TOLERANCE_M = 0.001

sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend.cosmos_skill.coops import CoopsClient, CoopsConfig  # noqa: E402  # path set up above
from backend.cosmos_skill.his import (  # noqa: E402  # path set up above
    CycleFile,
    describe_error,
    list_day_folder,
    read_station_file,
)
from backend.cosmos_skill.job import (  # noqa: E402  # path set up above
    ArchiveUnavailableError,
    DayResult,
)
from backend.cosmos_skill.k2 import K2StationFiles  # noqa: E402  # path set up above


def expected() -> dict[str, Any]:
    """Return what `skill.py` computed for each fixture day."""
    doc: dict[str, Any] = json.loads((FIXTURES / "expected.json").read_text())
    return doc


def _iso(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"


def reply(status: int, body: bytes, encoding: str | None = None) -> httpx.Response:
    """A reply whose body is still unread, as one from a socket is."""
    headers = {} if encoding is None else {"content-encoding": encoding}
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


@dataclass
class FakeNoaa:
    """An httpx transport answering from the fixture replies, and logging each request.

    Attributes:
        requests: The query parameters of each request received, in order.
        script: Replies to give first, one per request, each an exception to raise, a status
            code, or a (status, body) pair; the fixture answers once it is used up.
    """

    requests: list[dict[str, str]] = field(default_factory=list)
    script: list[Any] = field(default_factory=list)
    noaa_dir: Path = FIXTURES / "noaa"

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        params = dict(request.url.params)
        self.requests.append(params)
        if self.script:
            step = self.script.pop(0)
            if isinstance(step, Exception):
                raise step
            if isinstance(step, int):
                return reply(step, b"")
            if isinstance(step, tuple):
                return reply(step[0], step[1])
        return self.fixture_reply(params)

    def fixture_reply(self, params: dict[str, str]) -> httpx.Response:
        """The cached reply for a station and product, rows cut to the requested days."""
        name = f"{params['station']}_{params['product']}_20261122_20261129.json"
        path = self.noaa_dir / name
        if not path.exists():
            return reply(404, b"")
        doc = json.loads(path.read_text())
        low, high = _iso(params["begin_date"]), _iso(params["end_date"])
        for key in ("data", "predictions"):
            if key in doc:
                doc[key] = [r for r in doc[key] if low <= r["t"][:10] <= high]
        return reply(200, json.dumps(doc).encode())

    def client(self) -> httpx.AsyncClient:
        """An httpx client that sends to this fake."""
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


async def no_sleep(_seconds: float) -> None:
    """A sleep that returns at once, so retry and pacing waits cost nothing."""


def coops_config(attempts: int = 3, request_timeout_s: float = 5.0) -> CoopsConfig:
    """A CO-OPS config with no waits."""
    return CoopsConfig(
        url="https://coops.test/datagetter",
        attempts=attempts,
        backoff_s=0.0,
        request_timeout_s=request_timeout_s,
        pace_s=0.0,
        max_abs_m=100.0,
    )


def make_client(noaa: FakeNoaa, cache: Path, attempts: int = 3) -> CoopsClient:
    """A CO-OPS client on `noaa` with its cache in `cache`."""
    return CoopsClient(noaa.client(), cache, coops_config(attempts), sleep=no_sleep)


def make_k2(root: Path, timeout_s: float = 30.0) -> K2StationFiles:
    """The station-file archive at `root`, each call in a child process of about 0.2 s."""
    return K2StationFiles(root, timeout_s, 100.0)


@dataclass(frozen=True)
class FolderFiles:
    """The station files at `root` read in this process, for tests of what follows the read."""

    root: Path

    async def list_cycles(self, day: date) -> list[str]:
        """The cycles of a day, with the errors `K2StationFiles` raises."""
        try:
            return list_day_folder(self.root, day)
        except OSError as err:
            raise ArchiveUnavailableError(describe_error(err)) from err

    async def read(self, cycle: str) -> CycleFile:
        """One cycle's file."""
        folder = self.root / cycle[:4] / cycle[4:8]
        return read_station_file(folder / f"forecast_{cycle}_his.nc", 100.0)


def copy_day(day: str, target_root: Path) -> Path:
    """Copy a fixture day's station files under `target_root/YYYY/MMDD` and return the folder."""
    folder = target_root / "2026" / day
    folder.mkdir(parents=True, exist_ok=True)
    for source in (HIS_FIXTURES / "2026" / day).glob("forecast_*_his.nc"):
        _ = shutil.copy(source, folder / source.name)
    return folder


def write_his(
    path: Path,
    times_s: list[float],
    level: np.ndarray,
    names: list[str],
    epoch: str = "2026-11-23 00:00:00 +00:00",
    units: str = "m",
) -> None:
    """Write a small classic station file with the variables the reader uses.

    Args:
        path: Where to write it.
        times_s: Seconds since `epoch` per step.
        level: Water levels, shape (steps, stations). NaN and -999.0 are kept as written.
        names: The station names.
        epoch: The time origin.
        units: The units the water level declares.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with netCDF4.Dataset(path, "w", format="NETCDF3_CLASSIC") as out:
        _ = out.createDimension("time", None)
        _ = out.createDimension("name_len", 32)
        _ = out.createDimension("stations", len(names))
        t_out = out.createVariable("time", "f8", ("time",))
        t_out.units = f"seconds since {epoch}"
        t_out[:] = np.array(times_s)
        n_out = out.createVariable("station_name", "S1", ("stations", "name_len"))
        n_out[:] = netCDF4.stringtochar(np.array(names, dtype="S32"))
        w_out = out.createVariable("waterlevel", "f8", ("time", "stations"), fill_value=-999.0)
        w_out.units = units
        w_out[:] = level


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """A UTC datetime."""
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def max_difference_m(result: DayResult, want: dict[str, Any]) -> float:
    """Return the largest absolute difference in meters between a day's result and `skill.py`'s.

    Compares the pooled scores, each gauge's scores and each lead band's, for both the model
    and the tide prediction. Pair counts must agree exactly.

    Args:
        result: The Sentinel result.
        want: One day of `expected.json`, or the same shape from the live reference.

    Returns:
        The largest difference found.

    Raises:
        AssertionError: When a pair count differs or a score is missing.
    """
    pairs: list[tuple[Any, dict[str, Any]]] = [(result.overall, want["overall"])]
    pairs.extend((g.scores, want["gauges"][g.station]) for g in result.gauges if g.scores)
    pairs.extend((b.scores, w) for b, w in zip(result.by_lead, want["by_lead"], strict=True))
    worst = 0.0
    for got, ref in pairs:
        assert got is not None, "a score is missing"
        assert got.n == ref["n"], f"pair count {got.n} != {ref['n']}"
        for kind in ("model", "tide"):
            for stat in ("bias", "rmse", "sd", "p95"):
                worst = max(worst, abs(getattr(getattr(got, kind), stat) - ref[kind][stat]))
    return worst
