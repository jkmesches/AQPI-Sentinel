"""Run the test suite, as the tests workflow does.

Usage:
    python validation_tests/run_all.py pytest [--require-db]
    python validation_tests/run_all.py scripts [--require-db]
    python validation_tests/run_all.py js

A test file that imports pytest runs under pytest. The other test_*.py and test_*.sh files are
scripts that report through their exit status. The js group needs `npm ci` in frontend/ first.

The database tests skip unless SENTINEL_TEST_DB_URL and SENTINEL_TEST_DSN name scratch databases.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from xml.etree import ElementTree as ET

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
# Each limit is well inside its job's limit in tests.yml, so a hang is reported by file name. The
# two slowest scripts take about 140 s on a workstation, and the pytest files about 135 s.
SCRIPT_TIMEOUT_S = 480
JS_TIMEOUT_S = 60
PYTEST_TIMEOUT_S = 900
TIMED_OUT = 124
DB_VARS = ("SENTINEL_TEST_DB_URL", "SENTINEL_TEST_DSN")

# These read the live data server, or images saved from it, so their result says how the server
# is doing. Run them by hand.
LIVE_PROBES = frozenset(
    {
        "test_layer0_website.py",
        "test_layer1_endpoints.py",
        "test_layer2_radars.py",
        "test_layer3_timestamp.py",
        "test_layer3a_overlay.py",
        "test_layer4_tier1_stats.py",
        "test_layer4_tier2_heuristics.py",
    }
)
# Needs the original cosmos-skill tool, which is not in this repository.
MAY_SKIP = frozenset({"test_cosmos_skill_parity"})


@dataclass(frozen=True)
class Result:
    """The outcome of one test file."""

    name: str
    status: int
    seconds: float
    output: str


def uses_pytest(path: Path) -> bool:
    """Report whether a test file is written for pytest."""
    return re.search(r"^(import|from) pytest\b", path.read_text("utf-8"), re.MULTILINE) is not None


def pytest_files() -> list[Path]:
    """List the test files that run under pytest."""
    return sorted(p for p in TESTS.glob("test_*.py") if uses_pytest(p))


def require_exit(paths: list[Path], pattern: str) -> None:
    """Refuse a test that never sets its exit status, since it would pass whatever it found.

    Raises:
        ValueError: A file has no match for the pattern.
    """
    for path in paths:
        if not re.search(pattern, path.read_text("utf-8")):
            raise ValueError(f"{path.name} never sets its exit status, so it cannot fail")


def script_files() -> list[Path]:
    """List the Python and shell tests that run on their own."""
    python = [
        p for p in TESTS.glob("test_*.py") if p.name not in LIVE_PROBES and not uses_pytest(p)
    ]
    require_exit(python, r"sys\.exit\(|raise SystemExit")
    return sorted([*python, *TESTS.glob("test_*.sh")])


def js_files() -> list[Path]:
    """List the JavaScript entry points: each runner, and each test that has no runner."""
    js = TESTS / "js"
    alone = [
        p for p in js.glob("test_*.mjs") if not (js / p.name.replace("test_", "run_", 1)).exists()
    ]
    files = sorted([*js.glob("run_*.mjs"), *alone])
    require_exit(files, r"process\.exit\(")
    return files


def test_env() -> dict[str, str]:
    """Build the environment for a test process.

    The backend refuses to import without SENTINEL_DB_URL, so tests that never connect get an
    address that nothing answers.
    """
    return {
        "SENTINEL_DB_URL": "postgresql://x:x@127.0.0.1:1/x",
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PYTHONUNBUFFERED": "1",
    }


def run_bounded(command: list[str], timeout_s: float, output: IO[bytes] | None = None) -> int:
    """Run a command in its own process group and kill what is left of the group afterward.

    Args:
        command: The program and its arguments.
        timeout_s: The longest it may run.
        output: The file that collects its output, or None to share this process's own.

    Returns:
        Its exit status, or TIMED_OUT.
    """
    with subprocess.Popen(  # noqa: S603  fixed interpreters and files from this folder
        command,
        cwd=ROOT,
        env=test_env(),
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT if output else None,
        start_new_session=True,
    ) as process:
        try:
            return process.wait(timeout_s)
        except subprocess.TimeoutExpired:
            return TIMED_OUT
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


def run_file(path: Path) -> Result:
    """Run one test file and collect its output."""
    command = {".py": sys.executable, ".sh": "bash", ".mjs": "node"}[path.suffix]
    limit = JS_TIMEOUT_S if path.suffix == ".mjs" else SCRIPT_TIMEOUT_S
    start = time.monotonic()
    # A file, because a pipe stays open for as long as any child the test left behind.
    with tempfile.TemporaryFile() as output:
        status = run_bounded([command, str(path)], limit, output)
        _ = output.seek(0)
        text = output.read().decode("utf-8", "replace")
    if status == TIMED_OUT:
        text += f"\nstopped at the {limit} s limit"
    return Result(path.name, status, time.monotonic() - start, text)


def run_files(paths: list[Path], *, require_db: bool) -> int:
    """Run test files side by side and print the full output of the ones that fail.

    Args:
        paths: The test files.
        require_db: Count a script that skipped itself as a failure.

    Returns:
        The process exit status, 1 when any file failed or there were none to run.
    """
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        for future in as_completed([pool.submit(run_file, path) for path in paths]):
            result = future.result()
            last = (result.output.strip().splitlines() or [""])[-1]
            skipped = last.lower().startswith("skip")
            ok = result.status == 0 and not (skipped and require_db)
            word = "FAIL" if not ok else "skip" if skipped else "ok"
            print(f"{word:4}  {result.seconds:6.1f} s  {result.name}", flush=True)
            if not ok:
                failed.append(result.name)
                print(f"exit status {result.status}\n{result.output}", flush=True)
    print(f"\n{len(paths)} files, {len(failed)} failed{': ' if failed else ''}{', '.join(failed)}")
    return 1 if failed or not paths else 0


def untested_files(report: Path, files: list[Path]) -> list[str]:
    """List the pytest files that skipped a test or passed none.

    Args:
        report: The JUnit XML file pytest wrote.
        files: The files it was given.
    """
    passed: Counter[str] = Counter()
    skipped: Counter[str] = Counter()
    for case in ET.parse(report).iter("testcase"):  # noqa: S314  written by our own pytest run
        # A module that skips as a whole has an empty classname and its path as the name.
        where = case.get("classname") or case.get("name") or ""
        found = re.search(r"\btest_\w+", where)
        name = found.group() if found else where
        if case.find("skipped") is not None:
            skipped[name] += 1
        elif len(case.findall("failure")) + len(case.findall("error")) == 0:
            passed[name] += 1
    names = [p.stem for p in files if p.stem not in MAY_SKIP]
    return [
        f"{n}: {passed[n]} passed, {skipped[n]} skipped"
        for n in names
        if skipped[n] or not passed[n]
    ]


def run_pytest(*, require_db: bool) -> int:
    """Run the pytest files.

    Args:
        require_db: Count a file that skipped a test, or passed none, as a failure.

    Returns:
        Pytest's exit status, or 1 when it passed but require_db found an untested file.
    """
    files = pytest_files()
    if not files:
        print("no pytest files found")
        return 1
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "report.xml"
        options = ["-q", "-rs", "--timeout=60", f"--junitxml={report}"]
        status = run_bounded(
            [sys.executable, "-m", "pytest", *options, *(str(p) for p in files)], PYTEST_TIMEOUT_S
        )
        if status == TIMED_OUT:
            print(f"pytest was stopped at the {PYTEST_TIMEOUT_S} s limit")
        if status != 0 or not require_db:
            return status
        untested = untested_files(report, files)
    for line in untested:
        print(f"not fully tested: {line}")
    return 1 if untested else 0


def main() -> int:
    """Run the group named on the command line and return the process exit status."""
    parser = argparse.ArgumentParser(description="Run the Sentinel test suite.")
    _ = parser.add_argument("group", choices=("pytest", "scripts", "js"))
    _ = parser.add_argument(
        "--require-db",
        action="store_true",
        help="fail instead of skipping when a database test cannot run",
    )
    args = parser.parse_args()
    missing = [name for name in DB_VARS if not os.environ.get(name)]
    if args.require_db and missing:
        parser.error(f"--require-db needs {' and '.join(missing)}")
    if args.group == "pytest":
        return run_pytest(require_db=args.require_db)
    files = js_files() if args.group == "js" else script_files()
    return run_files(files, require_db=args.require_db)


if __name__ == "__main__":
    sys.exit(main())
