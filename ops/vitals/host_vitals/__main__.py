"""Run the program: python3 -m host_vitals --config FILE, or --print to look at one row."""

import argparse
import json
import logging
import signal
import sys
import threading
import time
from pathlib import Path
from types import FrameType
from typing import List, Optional

from host_vitals.facts import SlowFacts
from host_vitals.minute import Row
from host_vitals.sampler import SAMPLE_EVERY_S, Clock, Sampler
from host_vitals.sender import Sender, make_post, send_until
from host_vitals.settings import Settings, SettingsError, load
from host_vitals.spool import Spool

LOG = logging.getLogger("host_vitals")

PROC = Path("/proc")
CLOCK = Clock(time.time, time.monotonic)
PRINT_SAMPLES = 3


def sample_until(stop: threading.Event, sampler: Sampler, every_s: float) -> None:
    """Sample at a steady pace until told to stop.

    Args:
        stop: Set when the program ends.
        sampler: Takes the samples.
        every_s: Seconds between samples.
    """
    due = time.monotonic()
    while not stop.is_set():
        try:
            sampler.sample()
        except (OSError, ValueError, ArithmeticError, LookupError):
            # One odd counter must not end the program, and the next sample may be fine.
            LOG.exception("a sample failed")
        # After a delay, go on from now instead of catching up on missed samples.
        due = max(due + every_s, time.monotonic())
        _ = stop.wait(due - time.monotonic())


def run(settings: Settings, stop: threading.Event) -> None:
    """Sample and send until told to stop.

    Args:
        settings: Where to send and where to keep unsent rows.
        stop: Set to end the program.
    """
    spool = Spool(settings.state_dir / "unsent.sqlite")
    new_row = threading.Event()

    def keep(t: int, body: str) -> None:
        spool.add(t, body)
        new_row.set()

    def clock_set(now: float, moved: float) -> None:
        if moved < 0:
            spool.clock_set_back(now)
        else:
            spool.clock_set_forward(now - moved, now)

    # The clock may have been set back while the program wasn't running.
    spool.clock_set_back(CLOCK.now())
    facts = SlowFacts(PROC)
    sampler = Sampler(PROC, facts, CLOCK, keep, clock_set)
    sender = Sender(spool, make_post(settings.url, settings.token), time.time)
    # Daemon threads, since one that waits on a dead disk or server can't be joined.
    helpers = [
        threading.Thread(target=facts.refresh_until, args=(stop,), daemon=True, name="facts"),
        threading.Thread(
            target=send_until, args=(stop, new_row, sender), daemon=True, name="sender"
        ),
    ]
    for helper in helpers:
        helper.start()
    sample_until(stop, sampler, SAMPLE_EVERY_S)
    sampler.finish()


def print_row() -> None:
    """Sample for about 20 s and print the row that would be sent. Writes and sends nothing."""
    facts = SlowFacts(PROC)
    facts.refresh()
    rows: List[Row] = []
    sampler = Sampler(
        PROC, facts, CLOCK, lambda _t, body: rows.append(json.loads(body)), lambda _now, _s: None
    )
    for taken in range(PRINT_SAMPLES):
        if taken:
            time.sleep(SAMPLE_EVERY_S)
        sampler.sample()
    sampler.finish()
    # The samples can fall in two minutes, and one row is enough to look at.
    if rows:
        print(json.dumps(max(rows, key=lambda row: int(row["n"])), indent=2))


def main(arguments: Optional[List[str]] = None) -> int:
    """Run from the command line.

    Args:
        arguments: The arguments, or None for the program's own.

    Returns:
        The exit status, 2 for settings that can't be used.
    """
    parser = argparse.ArgumentParser(prog="host_vitals", description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/etc/host-vitals/settings.ini"))
    parser.add_argument("--print", action="store_true", help="print one row and send nothing")
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if options.print:
        print_row()
        return 0
    try:
        settings = load(options.config)
    except SettingsError as error:
        LOG.error("%s", error)  # noqa: TRY400  the message says it all
        return 2
    stop = threading.Event()

    def stop_soon(_number: int, _frame: Optional[FrameType]) -> None:
        # From another thread, since this one may hold the event's lock while it waits on it.
        threading.Thread(target=stop.set, daemon=True).start()

    for name in (signal.SIGTERM, signal.SIGINT):
        _ = signal.signal(name, stop_soon)
    run(settings, stop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
