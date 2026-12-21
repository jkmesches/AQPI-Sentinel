"""The station-file archive read through child processes: crashes, hangs, limits, and errors.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_k2.py

Real children run here, about 0.2 s each. Where a fault cannot be made on demand (a share that
hangs a listing, a process that outlives SIGKILL), a stand-in runner reports it.
"""

from __future__ import annotations

import asyncio
import json
import os
import resource
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import numpy as np
import pytest
from cosmos_skill_support import (
    GAUGES,
    HIS_FIXTURES,
    ROOT,
    FakeNoaa,
    copy_day,
    make_client,
    make_k2,
    write_his,
)
from typing_extensions import override

from backend import config
from backend.cosmos_skill import child as child_module
from backend.cosmos_skill import his as his_module
from backend.cosmos_skill import his_child
from backend.cosmos_skill import k2 as k2_module
from backend.cosmos_skill.child import ChildResult, ChildRunner, ChildStuckError
from backend.cosmos_skill.his import (
    CycleFile,
    HisFileError,
    from_json,
    read_station_file,
    to_json,
)
from backend.cosmos_skill.job import ArchiveUnavailableError, score_day
from backend.cosmos_skill.k2 import K2StationFiles, ReaderError

DAY = date(2026, 11, 28)
CYCLE = "20261128_1200"
NAME = f"forecast_{CYCLE}_his.nc"
FIXTURE = HIS_FIXTURES / "2026" / "1128" / NAME


def runner(timeout_s: float = 20.0, max_output: int = 1000) -> ChildRunner:
    return ChildRunner(timeout_s, max_output, ROOT, {"PATH": os.environ.get("PATH", "")})


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class StubRunner(ChildRunner):
    """A runner that reports one scripted ending and runs nothing."""

    def __init__(self, ending: ChildResult | Exception) -> None:
        super().__init__(1.0, 1, ROOT, {})
        self.ending = ending

    @override
    async def run(self, command: Sequence[str]) -> ChildResult:
        if isinstance(self.ending, Exception):
            raise self.ending
        return self.ending


def stubbed(ending: ChildResult | Exception) -> K2StationFiles:
    files = make_k2(HIS_FIXTURES, timeout_s=60.0)
    files._runner = StubRunner(ending)  # noqa: SLF001  # the one seam for faults of the share
    return files


def damage(folder: Path, value: int) -> None:
    """Overwrite byte 72 of a day's 12:00 file, inside a dimension length of its header."""
    data = bytearray((folder / NAME).read_bytes())
    data[72] = value
    _ = (folder / NAME).write_bytes(data)


# --- reading through a child ----------------------------------------------------------------


def test_a_child_returns_the_same_arrays_as_a_read_in_this_process() -> None:
    got = asyncio.run(make_k2(HIS_FIXTURES).read(CYCLE))
    want = read_station_file(FIXTURE, 100.0)
    assert (got.cycle, got.cycle_minute, got.names) == (want.cycle, want.cycle_minute, want.names)
    assert np.array_equal(got.minutes, want.minutes)
    assert np.array_equal(got.level, want.level, equal_nan=True)


def test_a_child_lists_the_cycles_of_a_day_and_none_for_a_day_without_a_folder() -> None:
    files = make_k2(HIS_FIXTURES)
    cycles = asyncio.run(files.list_cycles(DAY))
    assert len(cycles) == 23
    assert cycles == sorted(cycles)
    assert asyncio.run(files.list_cycles(date(2026, 11, 30))) == []


@pytest.mark.parametrize("value", [160, 245])
def test_a_damaged_header_byte_costs_one_file_and_not_the_process(
    tmp_path: Path, value: int
) -> None:
    # Read in this process, these two bytes crash it or allocate gigabytes.
    folder = copy_day("1128", tmp_path / "his")
    for path in folder.glob("*.nc"):
        if path.name not in (NAME, "forecast_20261128_1300_his.nc"):
            path.unlink()
    damage(folder, value)
    client = make_client(FakeNoaa(), tmp_path / "cache")
    result = asyncio.run(score_day(DAY, make_k2(tmp_path / "his"), client, GAUGES))
    assert result.status == "partial"
    assert (result.cycles, result.cycles_unreadable) == (1, 1)
    assert result.reason is not None
    assert CYCLE in result.reason
    assert result.overall is not None


def test_a_read_that_hangs_is_killed_and_the_next_read_works(tmp_path: Path) -> None:
    folder = tmp_path / "2026" / "1128"
    folder.mkdir(parents=True)
    os.mkfifo(folder / NAME)  # opening it waits for a writer that never comes
    files = make_k2(tmp_path, timeout_s=1.5)

    async def scenario() -> CycleFile:
        with pytest.raises(ArchiveUnavailableError, match=r"did not answer in 1\.5 s"):
            _ = await files.read(CYCLE)
        (folder / NAME).unlink()
        _ = (folder / NAME).write_bytes(FIXTURE.read_bytes())
        files._runner._timeout_s = 30.0  # noqa: SLF001  # time for a real read on a busy machine
        return await files.read(CYCLE)

    assert asyncio.run(scenario()).cycle == CYCLE


def test_a_missing_netcdf_library_is_the_readers_fault_and_not_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = (tmp_path / "netCDF4.py").write_text("raise ImportError('no netCDF4 here')")
    env = {**k2_module._child_env(), "PYTHONPATH": str(tmp_path)}  # noqa: SLF001  # the real one
    monkeypatch.setattr(k2_module, "_child_env", lambda: env)
    with pytest.raises(ReaderError, match="no netCDF4 here"):
        _ = asyncio.run(make_k2(HIS_FIXTURES).read(CYCLE))


def test_the_child_gets_none_of_the_backends_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTINEL_DB_URL", "postgresql://user:secret@db/x")
    env = k2_module._child_env()  # noqa: SLF001  # what the child is started with
    assert not [name for name in env if name.startswith("SENTINEL_")]
    assert env["OPENBLAS_NUM_THREADS"] == "1"


# --- how a child's ending maps to an error --------------------------------------------------


@pytest.mark.parametrize(
    ("result", "error", "message"),
    [
        (ChildResult(3, b"", b"x.nc cannot be read: bad\n", False), HisFileError, "x.nc cannot"),
        (ChildResult(-11, b"", b"", False), HisFileError, f"{NAME} ended its reader with SIGSEGV"),
        (ChildResult(-24, b"", b"", False), HisFileError, "SIGXCPU"),
        (ChildResult(-99, b"", b"", False), HisFileError, "signal 99"),
        (ChildResult(0, b"{}", b"", True), HisFileError, "more than a station file"),
        (ChildResult(0, b"{}", b"", False), HisFileError, "damaged data"),
        (ChildResult(1, b"", b"Traceback\nKeyError: 'q'\n", False), ReaderError, "KeyError: 'q'"),
        (ChildResult(1, b"", b"", False), ReaderError, "exit code 1"),
        (ChildResult(4, b"", b"stale file handle\n", False), ArchiveUnavailableError, "stale"),
    ],
)
def test_a_read_maps_each_way_a_child_can_end(
    result: ChildResult, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        _ = asyncio.run(stubbed(result).read(CYCLE))


@pytest.mark.parametrize(
    ("ending", "error", "message"),
    [
        (TimeoutError(), ArchiveUnavailableError, "did not answer in 60 s"),
        (ChildStuckError("process 7"), ArchiveUnavailableError, "still hung"),
        (ChildResult(4, b"", b"not mounted\n", False), ArchiveUnavailableError, "not mounted"),
        (ChildResult(1, b"", b"boom\n", False), ReaderError, "listing process failed: boom"),
    ],
)
def test_a_listing_maps_each_way_a_child_can_end(
    ending: ChildResult | Exception, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        _ = asyncio.run(stubbed(ending).list_cycles(DAY))


def test_a_hung_listing_fails_the_day_with_a_reason(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    client = make_client(noaa, tmp_path)
    result = asyncio.run(score_day(DAY, stubbed(TimeoutError()), client, GAUGES))
    assert result.status == "failed"
    assert result.reason == "station files unavailable: K2 did not answer in 60 s"
    assert noaa.requests == []


def test_the_archive_refuses_a_non_positive_limit() -> None:
    for timeout_s, max_abs_m in ((0.0, 100.0), (1.0, 0.0)):
        with pytest.raises(ValueError, match="must be above 0"):
            _ = K2StationFiles(HIS_FIXTURES, timeout_s, max_abs_m)


# --- the runner -----------------------------------------------------------------------------


def test_the_runner_returns_the_exit_code_and_both_streams() -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(5)"
    assert asyncio.run(runner().run(python(code))) == ChildResult(5, b"out\n", b"err\n", False)


def test_the_runner_reports_the_signal_that_ended_a_child() -> None:
    code = "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)"
    assert asyncio.run(runner().run(python(code))).returncode == -11


@pytest.mark.parametrize(("size", "truncated"), [(1000, False), (1001, True), (3_000_000, True)])
def test_output_past_the_limit_is_dropped_and_the_child_still_ends(
    size: int, truncated: bool
) -> None:
    code = f"import sys; sys.stdout.write('x' * {size})"
    result = asyncio.run(runner().run(python(code)))
    assert (result.returncode, len(result.stdout), result.truncated) == (0, 1000, truncated)


def sleeper(note: Path) -> list[str]:
    """A command that writes its process id to `note` within milliseconds and then sleeps."""
    return ["/bin/sh", "-c", 'echo $$ > "$0"; exec sleep 60', str(note)]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_child_past_its_time_limit_is_killed(tmp_path: Path) -> None:
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        _ = asyncio.run(runner(timeout_s=1.5).run(sleeper(tmp_path / "pid")))
    assert time.monotonic() - began < 10
    assert not alive(int((tmp_path / "pid").read_text()))


def test_a_cancelled_run_kills_its_child(tmp_path: Path) -> None:
    note = tmp_path / "pid"

    async def scenario() -> None:
        task = asyncio.create_task(runner(timeout_s=50).run(sleeper(note)))
        for _ in range(1000):
            if note.exists() and note.read_text():
                break
            await asyncio.sleep(0.02)
        _ = task.cancel()
        with pytest.raises(asyncio.CancelledError):
            _ = await task

    asyncio.run(scenario())
    assert not alive(int(note.read_text()))


def test_no_child_is_started_while_a_killed_one_is_still_there(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # SIGKILL cannot be ignored outside a hung kernel call, so the kill is replaced by nothing.
    monkeypatch.setattr(child_module, "_KILL_WAIT_S", 0.1)
    monkeypatch.setattr(asyncio.subprocess.Process, "kill", lambda _self: None)
    slow = runner(timeout_s=0.3)

    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            _ = await slow.run(python("import time; time.sleep(60)"))
        stuck = slow._killed  # noqa: SLF001  # the process this test must end itself
        assert stuck is not None
        with pytest.raises(ChildStuckError, match=str(stuck.pid)):
            _ = await slow.run(python("print(1)"))
        os.kill(stuck.pid, 9)
        _ = await asyncio.wait_for(stuck.wait(), 10)
        assert (await runner().run(python("print(1)"))).stdout == b"1\n"
        slow._timeout_s = 20.0  # noqa: SLF001  # time for a real start
        assert (await slow.run(python("print(2)"))).stdout == b"2\n"

    asyncio.run(scenario())
    assert "has not ended since it was killed" in caplog.text


def test_the_runner_refuses_a_limit_of_zero() -> None:
    for timeout_s, max_output in ((0.0, 10), (1.0, 0)):
        with pytest.raises(ValueError, match="must be above 0"):
            _ = runner(timeout_s, max_output)


# --- the child's own code -------------------------------------------------------------------


def test_the_child_limits_its_memory_cpu_time_and_core_dumps() -> None:
    code = (
        "import resource as r, signal\n"
        "from backend.cosmos_skill.his_child import limit_resources\n"
        "hard = r.getrlimit(r.RLIMIT_CORE)[1]\n"
        "r.setrlimit(r.RLIMIT_CORE, (hard, hard))\n"  # many shells start with cores already off
        "limit_resources()\n"
        "print(signal.alarm(0))\n"
        "print([r.getrlimit(k)[0] for k in (r.RLIMIT_AS, r.RLIMIT_CPU, r.RLIMIT_CORE)])\n"
        "try:\n"
        "    bytearray(2 << 30)\n"
        "except MemoryError:\n"
        "    print('refused')\n"
    )
    done = subprocess.run(
        python(code), cwd=ROOT, capture_output=True, text=True, timeout=60, check=True
    )
    alarm_s, *rest = done.stdout.splitlines()
    assert rest == [f"[{1 << 30}, 10, 0]", "refused"]
    assert config.COSMOS_SKILL_FILE_TIMEOUT_S < int(alarm_s) <= his_child.ORPHAN_LIMIT_S


@pytest.mark.parametrize("units", ["cm", "ft", ""])
def test_a_water_level_in_other_units_is_refused(tmp_path: Path, units: str) -> None:
    path = tmp_path / "forecast_20261123_0000_his.nc"
    write_his(path, [0.0, 600.0], np.ones((2, 1)), ["coops_1"], units=units)
    with pytest.raises(HisFileError, match="not in meters"):
        _ = read_station_file(path, 100.0)


def test_a_lower_hard_limit_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(resource, "getrlimit", lambda _kind: (5, 7))
    monkeypatch.setattr(resource, "setrlimit", lambda kind, pair: calls.append((kind, pair)))
    lower = his_child._lower  # noqa: SLF001  # a real hard limit could not be raised again
    lower(resource.RLIMIT_CPU, 10)
    lower(resource.RLIMIT_CPU, 3)
    assert [pair for _, pair in calls] == [(7, 7), (3, 3)]


def test_the_child_prints_a_listing_and_a_file_as_json(
    capfdbinary: pytest.CaptureFixture[bytes],
) -> None:
    assert his_child.main(["list", str(HIS_FIXTURES), "2026-11-22"]) == 0
    assert json.loads(capfdbinary.readouterr().out) == ["20261122_2000", "20261122_2200"]
    assert his_child.main(["read", str(FIXTURE), "100.0"]) == 0
    assert from_json(CYCLE, capfdbinary.readouterr().out).minutes.size == 121


def test_the_child_exits_with_a_code_and_a_message_free_of_the_path(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    junk = tmp_path / NAME
    _ = junk.write_bytes(b"not a netcdf file" * 20)
    assert his_child.main(["read", str(junk), "100.0"]) == his_child.EXIT_BAD_FILE
    assert his_child.main(["read", str(tmp_path / "gone" / NAME), "100.0"]) == 3
    assert his_child.main(["list", str(tmp_path / "gone"), "2026-11-22"]) == 4
    (tmp_path / "2026").mkdir()
    _ = (tmp_path / "2026" / "1122").write_text("a file where the day's folder should be")
    assert his_child.main(["list", str(tmp_path), "2026-11-22"]) == his_child.EXIT_NO_ARCHIVE

    def exhausted(*_a: object) -> CycleFile:
        raise MemoryError

    monkeypatch.setattr(his_child, "read_station_file", exhausted)
    assert his_child.main(["read", str(junk), "100.0"]) == his_child.EXIT_BAD_FILE
    lines = capfd.readouterr().err.splitlines()
    assert len(lines) == 5
    assert lines[1].endswith("No such file or directory")
    assert lines[2] == "the station-file archive is not mounted"
    assert lines[3] == "Not a directory"
    assert lines[4] == f"{NAME} needs too much memory"
    assert not [line for line in lines if str(tmp_path) in line]


def test_the_child_refuses_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="unknown mode 'write'"):
        _ = his_child.main(["write", "x", "y"])


def test_running_out_of_memory_in_the_library_is_a_bad_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exhausted(_path: Path) -> None:
        raise MemoryError

    monkeypatch.setattr(his_module, "_read_arrays", exhausted)
    with pytest.raises(HisFileError, match="cannot be read: MemoryError"):
        _ = read_station_file(FIXTURE, 100.0)


# --- the encoding and the time axis ---------------------------------------------------------


def test_the_encoding_keeps_each_value_and_nan(tmp_path: Path) -> None:
    path = tmp_path / "forecast_20261123_0000_his.nc"
    level = np.array([[0.1, np.nan], [1 / 3, -2.5e-17]])
    write_his(path, [0.0, 600.0], level, ["coops_1", "coops_2"])
    file = read_station_file(path, 100.0)
    again = from_json(file.cycle, to_json(file))
    assert np.array_equal(again.level, level, equal_nan=True)
    assert again.names == ("coops_1", "coops_2")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b"{}",
        b'{"minutes": [1, 2], "names": ["a"], "level": [[1.0]]}',
        b'{"minutes": [1, 2], "names": 5, "level": [[1.0], [2.0]]}',
        b'{"minutes": [1, 2], "names": ["a"], "level": [[1.0], [2.0, 3.0]]}',
        b'{"minutes": [2, 1], "names": ["a"], "level": [[1.0], [2.0]]}',
        b'{"minutes": [1, 99999999999999999999], "names": ["a"], "level": [[1.0], [2.0]]}',
    ],
)
def test_a_damaged_encoding_is_refused(body: bytes) -> None:
    with pytest.raises(HisFileError):
        _ = from_json(CYCLE, body)


@pytest.mark.parametrize(
    ("offset_min", "accepted"),
    [(-11, False), (-10, True), (10, True), (11, False), (720, False)],
)
def test_a_time_axis_must_start_within_one_step_of_the_named_cycle(
    tmp_path: Path, offset_min: int, accepted: bool
) -> None:
    path = tmp_path / "forecast_20261123_0100_his.nc"
    start = 3600.0 + 60.0 * offset_min
    write_his(path, [start, start + 600.0], np.zeros((2, 1)), ["coops_1"])
    if accepted:
        assert read_station_file(path, 100.0).minutes.size == 2
        return
    with pytest.raises(HisFileError, match="does not belong to the named cycle"):
        _ = read_station_file(path, 100.0)
