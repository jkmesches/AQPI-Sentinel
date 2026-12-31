"""Take a sample every 10 s and keep one row a minute."""

import json
import logging
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from host_vitals.counters import Reading, compare, read_counters, read_text
from host_vitals.facts import SlowFacts
from host_vitals.minute import Minute, WaitingRequests, minute_of

LOG = logging.getLogger("host_vitals")

SAMPLE_EVERY_S = 10.0
# NTP moves a clock by far less than this between two samples unless it steps it.
STEP_S = 1.0


class Clock(NamedTuple):
    """The two clocks, passed in so that tests can set them."""

    now: Callable[[], float]  # seconds since 1970
    monotonic: Callable[[], float]


class Sampler:
    """Turns readings into rows."""

    def __init__(
        self,
        proc: Path,
        facts: SlowFacts,
        clock: Clock,
        keep: Callable[[int, str], None],
        clock_set: Callable[[float, float], None],
    ) -> None:
        """Set up the sampler.

        Args:
            proc: The proc filesystem.
            facts: The slow facts to put in each row.
            clock: The clocks.
            keep: Takes a finished row, as its minute and JSON text.
            clock_set: Called when the clock was set, with the new time and the seconds that it
                moved, negative for back.
        """
        self._proc = proc
        self._facts = facts
        self._clock = clock
        self._keep = keep
        self._clock_set = clock_set
        self._boot_id = read_text(proc / "sys" / "kernel" / "random" / "boot_id").strip()
        self._waiting = WaitingRequests()
        self._before: Optional[Reading] = None
        self._minute: Optional[Minute] = None
        self._offset = clock.now() - clock.monotonic()

    def sample(self) -> None:
        """Take one sample, and finish the minute before if a new one has begun."""
        now, at = self._clock.now(), self._clock.monotonic()
        moved, self._offset = now - at - self._offset, now - at
        if abs(moved) > STEP_S:
            LOG.warning("the clock was set by %+.0f s", moved)
            if self._minute is not None and self._minute.start > now:
                # The open minute has a time that hasn't come yet.
                self._minute = None
            self._clock_set(now, moved)
        if self._minute is not None and self._minute.start != minute_of(now):
            self.finish()
        reading = read_counters(self._proc, at)
        waiting = self._waiting.update(reading)
        before, self._before = self._before, reading
        if before is None or reading.at <= before.at:
            return
        sample = compare(before, reading)
        for mount, count in waiting.items():
            sample.groups["nfs"].setdefault(mount, {})["waiting"] = count
        if self._minute is None:
            self._minute = Minute(minute_of(now))
        self._minute.add(sample)

    def finish(self) -> None:
        """Hand over the open minute."""
        minute, self._minute = self._minute, None
        if minute is not None and minute.samples:
            row = minute.row(self._boot_id, self._facts.latest())
            self._keep(minute.start, json.dumps(row, allow_nan=False, separators=(",", ":")))
