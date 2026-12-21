"""Run a short-lived child process with limits on its time and output."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

log = logging.getLogger(__name__)

_CHUNK: Final = 65536
_KILL_WAIT_S: Final = 5.0


class ChildStuckError(RuntimeError):
    """An earlier child that has not ended although it was killed."""


@dataclass(frozen=True)
class ChildResult:
    """How a child ended and what it printed.

    Attributes:
        returncode: The exit code, or minus the signal number that ended it.
        stdout: Its output, cut at the runner's limit.
        stderr: Its error output, cut at the same limit.
        truncated: True when it printed more to stdout than the limit.
    """

    returncode: int
    stdout: bytes
    stderr: bytes
    truncated: bool


class ChildRunner:
    """Runs one command at a time, killing it at a time limit.

    A process waiting on a dead share can outlive SIGKILL. No further child is started while one
    does, so a long outage leaves one process behind instead of one per call.

    Args:
        timeout_s: Seconds a child may run, above 0.
        max_output: Bytes kept of each output stream, above 0. The rest is read and dropped.
        cwd: The folder children start in.
        env: The environment children get, in place of this process's.

    Raises:
        ValueError: For a limit of 0 or less.
    """

    def __init__(
        self, timeout_s: float, max_output: int, cwd: Path, env: Mapping[str, str]
    ) -> None:
        if timeout_s <= 0 or max_output <= 0:
            raise ValueError("timeout_s and max_output must be above 0")
        self._timeout_s = timeout_s
        self._max_output = max_output
        self._cwd = cwd
        self._env = dict(env)
        self._killed: asyncio.subprocess.Process | None = None

    async def run(self, command: Sequence[str]) -> ChildResult:
        """Run a command to its end and return what it printed.

        Args:
            command: The program and its arguments.

        Returns:
            The exit code and output.

        Raises:
            TimeoutError: When the child ran past the time limit. It has been killed.
            ChildStuckError: When an earlier child is still there after its kill.
            OSError: When the child cannot be started.
        """
        if self._killed is not None and self._killed.returncode is None:
            raise ChildStuckError(f"process {self._killed.pid} has not ended since it was killed")
        self._killed = None
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._cwd,
            env=self._env,
        )
        try:
            async with asyncio.timeout(self._timeout_s):
                (out, cut), (err, _), code = await asyncio.gather(
                    _read_capped(process.stdout, self._max_output),
                    _read_capped(process.stderr, self._max_output),
                    process.wait(),
                )
        finally:
            if process.returncode is None:
                await self._kill(process)
        return ChildResult(code, out, err, cut)

    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        """Kill a child and give it a few seconds to end."""
        self._killed = process
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        try:
            async with asyncio.timeout(_KILL_WAIT_S):
                _ = await process.wait()
        except TimeoutError:
            log.warning("child process %d has not ended since it was killed", process.pid)


async def _read_capped(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    """Read a stream to its end, returning the first `limit` bytes and whether there were more.

    Reading on past the limit keeps the child from blocking on a full pipe.
    """
    if stream is None:
        return b"", False
    kept = bytearray()
    cut = False
    while chunk := await stream.read(_CHUNK):
        room = limit - len(kept)
        kept += chunk[:room]
        cut = cut or len(chunk) > room
    return bytes(kept), cut
