"""Judging a server from its newest row, and limiting how often it may push.

A verdict has two halves. `summary` is general and goes to the public checks and alarms. `detail`
names things and goes only to the pages behind the login.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, cast

from .message import MAX_ROW_LEAD, is_number, is_pair

# The script sends once a minute and waits at most 5 minutes between tries, so 10 minutes without
# a message is more than a slow retry.
SILENT_AFTER = timedelta(minutes=10)
DISK_WARN_PCT = 90.0
DISK_FAIL_PCT = 95.0

State = Literal["pass", "warn", "fail", "skip"]


@dataclass(frozen=True)
class Contact:
    """What Sentinel knows about a server from its last message.

    Attributes:
        received_at: When the message arrived.
        clock_offset_s: How far the server's clock was ahead, or None when it didn't say.
        script: The version of the sending script.
        refused_since: When Sentinel began refusing all of its rows, or None.
    """

    received_at: datetime
    clock_offset_s: float | None
    script: str
    refused_since: datetime | None = None


@dataclass(frozen=True)
class Verdict:
    """The judgment of one server.

    Attributes:
        state: The check's status.
        summary: What is wrong in general words, without names or readings.
        reason: A short code for it.
        detail: What exactly is wrong, which may name a disk.
    """

    state: State
    summary: str
    reason: str
    detail: str = ""


def judge(
    contact: Contact | None,
    newest: tuple[datetime, Mapping[str, object]] | None,
    now: datetime,
    listening_since: datetime,
) -> Verdict:
    """Judge a server.

    Args:
        contact: Its last message, or None when it has never sent one.
        newest: The time and readings of its newest row, or None when it has none.
        now: The current time with a zone.
        listening_since: When this Sentinel started. Silence before that is Sentinel's own.

    Returns:
        The verdict. A skip with the reason `awaiting_verdicts` or `source_out_of_window` is one
        that the alarm engine takes as no answer, which leaves an open alarm as it is.
    """
    if contact is None:
        return Verdict("skip", "has not reported yet", "never_reported")
    if now - contact.received_at >= SILENT_AFTER:
        if now - listening_since < SILENT_AFTER:
            return Verdict("skip", "waiting for a new report", "awaiting_verdicts")
        minutes = (now - contact.received_at) // timedelta(minutes=1)
        return Verdict("fail", "not reporting", "silent", f"last message {minutes} min ago")
    current = newest is not None and now - newest[0] < SILENT_AFTER
    verdict = _judge_disks(newest[1]) if newest is not None and current else None
    if verdict is not None and verdict.reason == "disk":
        return verdict
    older = Verdict("skip", "reporting, sending older readings", "source_out_of_window")
    return _judge_messages(contact, now) or verdict or older


def _judge_messages(contact: Contact, now: datetime) -> Verdict | None:
    """Say what is wrong with a server's messages, which its newest row can't show."""
    # With a wrong clock the rows are refused, or look older or newer than they are.
    offset = contact.clock_offset_s
    if offset is not None and abs(offset) > MAX_ROW_LEAD.total_seconds():
        side = "ahead" if offset > 0 else "behind"
        detail = f"{abs(offset) / 60:.0f} min {side}"
        return Verdict("warn", "its clock is wrong", "clock", detail)
    if contact.refused_since is not None and now - contact.refused_since >= SILENT_AFTER:
        minutes = (now - contact.refused_since) // timedelta(minutes=1)
        return Verdict("warn", "its readings can't be stored", "refused", f"for {minutes} min")
    return None


def _judge_disks(data: Mapping[str, object]) -> Verdict:
    disks = data.get("filesystems")
    if not isinstance(disks, dict) or not disks:
        # The script leaves them out when it can't read them, as on a disk that hangs. A pass
        # here would close the alarm on that disk.
        return Verdict("warn", "its disks can't be read", "no_disks")
    worst, which = 0.0, ""
    for mount, readings in disks.items():
        for name in ("used_pct", "inodes_pct"):
            value = _peak(readings.get(name)) if isinstance(readings, dict) else None
            if value is not None and value > worst:
                worst, which = value, f"{mount} {name.removesuffix('_pct')} {value:.1f}%"
    if worst >= DISK_FAIL_PCT:
        return Verdict("fail", "a disk is almost full", "disk", which)
    if worst >= DISK_WARN_PCT:
        return Verdict("warn", "a disk is filling up", "disk", which)
    return Verdict("pass", "reporting, no problems found", "ok")


def _peak(value: object) -> float | None:
    if is_pair(value):
        return float(cast("list[float]", value)[1])
    return float(cast("float", value)) if is_number(value) else None


class MessageRate:
    """A limit on the messages each server may send in a period.

    Args:
        limit: The most messages in the period, at least 1.
        period_s: The period, seconds.
        clock: Seconds that only go forward, replaceable in tests.
    """

    def __init__(self, limit: int, period_s: float, clock: Callable[[], float]) -> None:
        self._limit = limit
        self._period_s = period_s
        self._clock = clock
        self._sent: dict[int, deque[float]] = {}

    def take(self, number: int) -> float:
        """Count a message from a server, unless it is over the limit.

        Args:
            number: The server's number.

        Returns:
            0 when the message may go on, or the seconds until the next one may.
        """
        now = self._clock()
        sent = self._sent.setdefault(number, deque())
        while sent and now - sent[0] >= self._period_s:
            _ = sent.popleft()
        if len(sent) >= self._limit:
            return self._period_s - (now - sent[0])
        sent.append(now)
        return 0.0
