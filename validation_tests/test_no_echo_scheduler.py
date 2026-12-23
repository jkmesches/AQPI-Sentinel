"""No fault in an echo check may become a result that opens an alarm.

Run with pytest from the project root:

    python -m pytest validation_tests/test_no_echo_scheduler.py

The checks run through the scheduler's own loop, with stand-ins for the store and the alarm engine
that keep what they are given. `test_no_echo_db.py` runs the same faults into the real alarm engine
and Postgres.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from no_echo_rig import KMUX_SIZE, XSWR, Recorder, Rig, odd_picture, scheduler, turn
from no_echo_support import blank, frame

from backend import fs_products
from backend.alarms.suppression import is_inconclusive
from backend.checks import layer2_backend_radar as lb2
from backend.checks import layer3_echo as echo
from backend.checks import layer4_image as l4
from backend.checks.base import Check, CheckResult
from backend.no_echo import tracker

FAULTS = [
    MemoryError("injected"),
    TimeoutError(),
    KeyError("XSWR"),
    # The scheduler has rules of its own for these two.
    httpx.ReadTimeout("slow"),
    socket.gaierror(-2, "Name or service not known"),
]
ODD_PICTURES = [odd_picture(b"cHRM", b","), odd_picture(b"iCCP", b"")]


@pytest.fixture(name="rig")
def _rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Rig]:
    monkeypatch.setattr(fs_products, "_backend_root", lambda: str(tmp_path))
    monkeypatch.setattr(lb2, "_lb_last_verdict", {})
    return lambda *alerting: Rig(alerting)


def checks(it: Rig) -> list[Check]:
    """One radar's check and the group's."""
    return [it.checks[XSWR], it.fleet]


def run_through(check: Check) -> CheckResult:
    """The one result the scheduler stores and hands to the alarm engine."""
    seen = Recorder()
    got = asyncio.run(turn(scheduler(seen, seen), check))
    assert seen.written == seen.judged == [got]
    return got


@pytest.mark.parametrize("error", FAULTS, ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("named", [(), (XSWR,)], ids=["trial", "named"])
def test_an_unexpected_error_is_an_inconclusive_skip(
    rig: Callable[..., Rig],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    named: tuple[str, ...],
) -> None:
    def boom(*_args: object) -> None:
        raise error

    monkeypatch.setattr(tracker, "shared", boom)
    for check in checks(rig(*named)):
        got = run_through(check)
        assert is_inconclusive(got.status, got.payload)
        assert got.payload["internal_error"] == type(error).__name__
        assert got.payload["on_trial"] is not bool(named)
        assert got.payload["reason"] == (echo.UNDECIDED if named else echo.ON_TRIAL)
        assert got.payload.get("would_return") == (None if named else "skip")
        assert got.summary.startswith("on trial, alerts nobody: ") is not bool(named)
        assert "internal error" in got.summary


def test_a_fault_in_the_trial_wrapper_is_no_error_either(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_result: CheckResult) -> CheckResult:
        raise TypeError("injected")

    monkeypatch.setattr(echo, "on_trial", boom)
    for check in checks(rig()):
        got = run_through(check)
        assert (got.status, got.payload["reason"]) == ("skip", echo.ON_TRIAL)
        assert got.payload["internal_error"] == "TypeError"


@pytest.mark.parametrize("content", ODD_PICTURES, ids=["struct.error", "IndexError"])
def test_a_picture_the_decoder_chokes_on_is_reported(
    rig: Callable[..., Rig], content: bytes
) -> None:
    it = rig()
    asyncio.run(it.watch.take(XSWR, it.now, blank()))
    it.put_kmux(it.now, content)
    got = run_through(it.checks[XSWR])
    assert got.payload["reason"] == echo.ON_TRIAL
    assert "KMUX read failed: " in got.summary
    assert "internal_error" not in got.payload


@pytest.mark.parametrize("content", ODD_PICTURES, ids=["struct.error", "IndexError"])
def test_an_odd_picture_from_an_image_check_is_logged(
    rig: Callable[..., Rig], caplog: pytest.LogCaptureFixture, content: bytes
) -> None:
    it = rig()
    asyncio.run(it.watch.take(XSWR, it.now, content))
    assert it.watch.frames.wants(XSWR, it.now)
    assert "XSWR frame of" in caplog.text


def test_an_image_check_keeps_its_result_when_the_echo_checks_fail(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    it, taken = rig(), []

    async def boom(*args: object) -> None:
        taken.append(args)
        raise MemoryError("injected")

    monkeypatch.setattr(it.watch.frames, "offer", boom)
    monkeypatch.setattr(fs_products, "available", lambda: True)
    folder = Path(fs_products.plots_dir(XSWR, "Reflectivity", it.now))
    folder.mkdir(parents=True)
    name = f"{fs_products.plot_folder(XSWR)}_CorrReflectivity_{it.now:%Y%m%d-%H%M}.png"
    (folder / name).write_bytes(frame())
    got = []
    for takers in ([], [it.watch.take]):
        monkeypatch.setattr(l4, "FRAME_TAKERS", takers)
        got.append(run_through(l4.Layer4ImageCheck(kind="xband", identifier=XSWR)))
    assert len(taken) == 1
    assert got[0].status in ("pass", "warn")
    assert got[0].status == got[1].status


def test_a_slow_run_is_never_given_a_result_by_the_scheduler(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler has no time limit for a run, so a slow one still ends in its own skip."""

    async def run() -> None:
        it, seen, release = rig(), Recorder(), asyncio.Event()
        check = it.checks[XSWR]
        monkeypatch.setattr(check, "cadence_s", 0.01)
        monkeypatch.setattr(it.watch.kmux, "refresh", release.wait)
        loop = scheduler(seen, seen)
        vars(loop)["_max_wait_s"] = 0.01
        task = asyncio.create_task(turn(loop, check))
        done, _ = await asyncio.wait({task}, timeout=0.5)
        assert not done
        assert seen.written == seen.judged == []
        release.set()
        got = await task
        assert got.payload["reason"] == echo.ON_TRIAL
        assert seen.written == [got]

    asyncio.run(run())


def test_stopping_during_a_run_stores_nothing(
    rig: Callable[..., Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        it, seen, started = rig(), Recorder(), asyncio.Event()

        async def hang() -> None:
            started.set()
            await asyncio.sleep(30)

        monkeypatch.setattr(it.watch.kmux, "refresh", hang)
        task = asyncio.create_task(scheduler(seen, seen)._loop(it.checks[XSWR]))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen.written == seen.judged == []

    asyncio.run(run())


def test_a_failed_dependency_or_uplink_changes_no_result(rig: Callable[..., Rig]) -> None:
    async def run() -> None:
        it, seen = rig(), Recorder()
        loop = scheduler(seen, seen)
        loop._depends_on[it.checks[XSWR].id] = it.checks[XSWR].depends_on
        loop._latest_status["layer2.backend.XSWR"] = "fail"
        vars(loop.ctx)["network"] = SimpleNamespace(online=False, snapshot=dict)
        for check in checks(it):
            assert (await turn(loop, check)).payload["reason"] == echo.ON_TRIAL

    asyncio.run(run())


def test_a_named_radar_can_still_warn_through_the_scheduler(rig: Callable[..., Rig]) -> None:
    """The guard must not swallow the one result that matters."""

    async def run() -> None:
        it, seen = rig(XSWR), Recorder()
        loop = scheduler(seen, seen)
        for _ in range(14):
            await it.publish(blank())
            await turn(loop, it.checks[XSWR])
            it.step()
        assert [r.status for r in seen.judged] == ["skip"] * 13 + ["warn"]

    asyncio.run(run())


def test_the_odd_pictures_are_whole_apart_from_one_chunk() -> None:
    """Pictures refused for another reason would leave the tests above proving nothing."""
    assert len(ODD_PICTURES[0]) == len(blank(KMUX_SIZE)) + 13
    assert len(ODD_PICTURES[1]) == len(blank(KMUX_SIZE)) + 12
