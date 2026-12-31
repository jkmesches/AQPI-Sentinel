"""Reading a pushed message into rows that Postgres will accept.

A message is JSON with a `format`, the `script` version, `sent_at`, and up to 60 one-minute rows. A
row that can't be stored is refused by itself, with a reason, and the others go on. Only a message
that can't be read at all is refused whole.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

FORMAT = 1
MAX_ROWS = 60
MAX_MESSAGE_BYTES = 256 * 1024
MAX_ROW_BYTES = 16 * 1024
MAX_ROW_AGE = timedelta(days=8)
MAX_ROW_LEAD = timedelta(minutes=2)
# A full minute has 6 samples. The bound only keeps a nonsense count out of the averages.
MAX_SAMPLES = 60
# How deep a group may nest: {"disks": {"sda": {"read_ms": ...}}} is 2 below its row, and one
# more is left for a new group.
MAX_DEPTH = 3
MAX_KEY_CHARS = 200
MAX_TEXT_CHARS = 200
MAX_LIST = 10
# A server with 15 disks and mounts has about 150, and 16 KB would hold 1,800. The rows of a plot
# are combined by reading, so this also bounds the memory one row can cost.
MAX_READINGS = 1000
# Beyond this a double no longer holds whole numbers, and no reading comes near it.
MAX_NUMBER = 1e18
# Postgres writes a stored number out in full, so 1e-300 would come back as 300 characters.
MIN_NUMBER = 1e-9
# Counts of blocked processes by name, the one group whose values must all be numbers.
BLOCKED_GROUP = "blocked_names"

_MINUTE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00Z", re.ASCII)
_SECOND = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
_OWN_FIELDS = frozenset({"t", "n", "boot_id"})

Path = tuple[str, ...]


class MessageError(Exception):
    """The message can't be read, so none of its rows were."""


class UnknownFormatError(MessageError):
    """The message has a format number this version doesn't read."""


class TooManyRowsError(MessageError):
    """The message has more rows than one message may hold."""


class RowError(ValueError):
    """One row can't be stored. The text is the reason sent back to the server."""


@dataclass(frozen=True)
class Row:
    """One minute of one server.

    Attributes:
        t: The start of the minute, UTC.
        n: How many samples the minute holds.
        boot_id: Which boot it belongs to, or None when the server didn't say.
        data: The readings by group.
    """

    t: datetime
    n: int
    boot_id: str | None
    data: dict[str, object]


@dataclass(frozen=True)
class Refusal:
    """A row that was not stored.

    Attributes:
        index: Its place in the message, from 0.
        t: Its time as the server wrote it, or None when that wasn't a short text.
        reason: `future`, `old`, `bad_time`, `too_large`, or `invalid`.
    """

    index: int
    t: str | None
    reason: str


@dataclass(frozen=True)
class Message:
    """A message that was read.

    Attributes:
        script: The version of the sending script, or "" when it isn't a short text.
        sent_at: When the server says it sent the message, or None when it didn't say.
        rows: The rows to store, without a second row for the same minute.
        repeated: How many rows were left out as a second row for their minute.
        refused: The rows that can't be stored.
    """

    script: str
    sent_at: datetime | None
    rows: tuple[Row, ...]
    repeated: int
    refused: tuple[Refusal, ...]


def parse_message(body: bytes, now: datetime) -> Message:
    """Read a message.

    Args:
        body: The request's body.
        now: The current time with a zone, which the rows' ages are measured from.

    Returns:
        The message, with its rows sorted into the ones to store and the ones refused.

    Raises:
        UnknownFormatError: If `format` is a number other than FORMAT.
        TooManyRowsError: If there are more than MAX_ROWS rows.
        MessageError: If the body isn't a JSON object with a `format` and a list of `rows`.
    """
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise MessageError("the body is not JSON") from err
    if not isinstance(doc, dict):
        raise MessageError("the body is not a JSON object")
    version = doc.get("format")
    if isinstance(version, bool) or not isinstance(version, int):
        raise MessageError("format is not a whole number")
    if version != FORMAT:
        raise UnknownFormatError(f"this Sentinel reads format {FORMAT}")
    raw = doc.get("rows")
    if not isinstance(raw, list):
        raise MessageError("rows is not a list")
    if len(raw) > MAX_ROWS:
        raise TooManyRowsError(f"a message holds at most {MAX_ROWS} rows")
    rows: dict[datetime, Row] = {}
    refused = []
    for index, item in enumerate(raw):
        try:
            row = parse_row(item, now)
        except RowError as err:
            refused.append(Refusal(index, _shown_time(item), str(err)))
        else:
            _ = rows.setdefault(row.t, row)
    script = doc.get("script")
    return Message(
        script=script if isinstance(script, str) and _storable(script) else "",
        sent_at=_parse_time(doc.get("sent_at"), _SECOND),
        rows=tuple(rows.values()),
        repeated=len(raw) - len(refused) - len(rows),
        refused=tuple(refused),
    )


def parse_row(item: object, now: datetime) -> Row:
    """Check one row.

    Args:
        item: The row as decoded from JSON.
        now: The current time with a zone.

    Returns:
        The row.

    Raises:
        RowError: If it can't be stored, with the reason to send back.
    """
    if not isinstance(item, dict):
        raise RowError("invalid")
    t = _parse_time(item.get("t"), _MINUTE)
    if t is None:
        raise RowError("bad_time")
    if t > now + MAX_ROW_LEAD:
        raise RowError("future")
    if t < now - MAX_ROW_AGE:
        raise RowError("old")
    n, boot_id = item.get("n"), item.get("boot_id")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_SAMPLES:
        raise RowError("invalid")
    if boot_id is not None and not (isinstance(boot_id, str) and _storable(boot_id)):
        raise RowError("invalid")
    data = {k: v for k, v in item.items() if k not in _OWN_FIELDS}
    blocked = data.get(BLOCKED_GROUP, {})
    if not isinstance(blocked, dict) or not all(is_number(v) for v in blocked.values()):
        raise RowError("invalid")
    if not _is_group(data):
        raise RowError("invalid")
    if len(json.dumps(data)) > MAX_ROW_BYTES or sum(1 for _ in leaves(data)) > MAX_READINGS:
        raise RowError("too_large")
    return Row(t, n, boot_id, _without_tiny(data))


def leaves(data: Mapping[str, object]) -> Iterator[tuple[Path, object]]:
    """List a row's readings with their paths.

    Args:
        data: The readings by group.

    Yields:
        The path and value of each reading that is not itself a group.
    """
    waiting: list[tuple[Path, Mapping[str, object]]] = [((), data)]
    while waiting:
        path, group = waiting.pop()
        for key, value in group.items():
            if isinstance(value, dict):
                waiting.append(((*path, key), value))
            else:
                yield (*path, key), value


def is_number(value: object) -> bool:
    """Say whether a value is a finite reading, which a JSON true or false is not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # False for NaN and infinity too. math.isfinite raises on a whole number too big for a float.
    return abs(value) <= MAX_NUMBER


def is_pair(value: object) -> bool:
    """Say whether a value is a mean and a maximum."""
    return isinstance(value, list) and len(value) == 2 and all(is_number(v) for v in value)


def _is_group(data: Mapping[str, object]) -> bool:
    """Say whether all the names and values in a row's groups can be stored."""
    waiting: list[tuple[int, Mapping[str, object]]] = [(0, data)]
    while waiting:
        depth, group = waiting.pop()
        for key, value in group.items():
            if len(key) > MAX_KEY_CHARS or not _is_text(key):
                return False
            if isinstance(value, dict):
                if depth >= MAX_DEPTH:
                    return False
                waiting.append((depth + 1, value))
            elif not _is_reading(value):
                return False
    return True


def _without_tiny(data: Mapping[str, object]) -> dict[str, object]:
    """Copy a row's readings with numbers nearer to zero than MIN_NUMBER set to zero."""

    def kept(value: object) -> object:  # bounded: _is_group has checked the depth
        if isinstance(value, dict):
            return {k: kept(v) for k, v in value.items()}
        if isinstance(value, list):
            return [kept(v) for v in value]
        return 0 if isinstance(value, float) and abs(value) < MIN_NUMBER else value

    return {k: kept(v) for k, v in data.items()}


def _is_reading(value: object) -> bool:
    if isinstance(value, bool) or is_number(value) or is_pair(value):
        return True
    if isinstance(value, str):
        return _storable(value)
    return (
        isinstance(value, list)
        and len(value) <= MAX_LIST
        and all(isinstance(v, str) and _storable(v) for v in value)
    )


def _storable(text: str) -> bool:
    return len(text) <= MAX_TEXT_CHARS and _is_text(text)


def _is_text(text: str) -> bool:
    """Say whether Postgres can hold a text: no null characters and no half surrogate pairs."""
    if "\x00" in text:
        return False
    try:
        _ = text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _parse_time(value: object, shape: re.Pattern[str]) -> datetime | None:
    if not isinstance(value, str) or not shape.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _shown_time(item: object) -> str | None:
    t = item.get("t") if isinstance(item, dict) else None
    return t if isinstance(t, str) and len(t) <= MAX_KEY_CHARS and _is_text(t) else None
