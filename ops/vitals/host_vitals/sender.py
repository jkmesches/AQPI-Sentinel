"""Send the waiting rows to Sentinel, and decide from its answer what happens to them."""

import json
import logging
import random
import re
import socket
import ssl
import threading
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from typing import Callable, Dict, List, NamedTuple, Optional
from urllib.parse import urlsplit

from host_vitals import FORMAT, VERSION
from host_vitals.minute import iso
from host_vitals.spool import Spool, Waiting

LOG = logging.getLogger("host_vitals")

MAX_ROWS = 60
# Sentinel takes 256 KB, and this leaves room for the text around the rows.
MAX_CHARS = 240000
MAX_ANSWER_BYTES = 65536
# The first limit is for one read or write, and the second for the whole exchange.
QUIET_TIMEOUT_S = 20.0
WHOLE_TIMEOUT_S = 60.0
# Sentinel allows 12 messages a minute.
NEXT_MESSAGE_S = 6.0
FIRST_RETRY_S = 5.0
LONGEST_RETRY_S = 300.0
FAILURES_BEFORE_HALVING = 3
# For answers that only a person can change (e.g., a withdrawn token).
SLOW_RETRY_S = 600.0
SPREAD_S = 20.0


class Answer(NamedTuple):
    """Sentinel's answer. Status 0 means that none came, and why is then the kind of error."""

    status: int
    body: bytes = b""
    retry_after_s: Optional[float] = None
    why: str = ""


class Outcome(NamedTuple):
    """What Sentinel did with the rows of one message."""

    done: List[int]
    refused: Dict[str, List[Waiting]]  # by reason
    early: int  # rows that it called "future"


def _retry_after(value: Optional[str]) -> Optional[float]:
    """Read a Retry-After header in seconds, ignoring the date form."""
    if value is not None and re.match(r"\s*[0-9]{1,6}\s*$", value):
        return min(LONGEST_RETRY_S, float(value))
    return None


def _cut(connection: socket.socket) -> None:
    """End a connection from another thread, which wakes the thread that reads it."""
    try:
        # The plain socket's own method, since the TLS one would change the object in use.
        socket.socket.shutdown(connection, socket.SHUT_RDWR)
    except OSError:
        LOG.debug("the connection had ended already")


def make_post(url: str, token: str) -> Callable[[bytes], Answer]:
    """Return a function that posts a message and gives back the answer.

    It talks to that one server. It follows no redirect, which could carry the token elsewhere.

    Args:
        url: Sentinel's address for vitals.
        token: This server's token.

    Returns:
        The function. It doesn't raise when Sentinel can't be reached.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    context = ssl.create_default_context()
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": "host-vitals/" + VERSION,
    }

    def connect() -> HTTPConnection:
        if parts.scheme == "https":
            return HTTPSConnection(host, parts.port, timeout=QUIET_TIMEOUT_S, context=context)
        return HTTPConnection(host, parts.port, timeout=QUIET_TIMEOUT_S)

    def post(message: bytes) -> Answer:
        connection = connect()
        cutter: Optional[threading.Timer] = None
        try:
            connection.connect()
            cutter = threading.Timer(WHOLE_TIMEOUT_S, _cut, (connection.sock,))
            cutter.daemon = True
            cutter.start()
            connection.request("POST", parts.path or "/", message, headers)
            reply = connection.getresponse()
            body = reply.read(MAX_ANSWER_BYTES) if reply.status == 200 else b""
            return Answer(reply.status, body, _retry_after(reply.getheader("Retry-After")))
        except (OSError, HTTPException, ValueError) as error:
            # Only the kind goes to the log. The text can quote a server that echoes the token.
            return Answer(0, why=type(error).__name__)
        finally:
            if cutter is not None:
                cutter.cancel()
            connection.close()

    return post


def read_outcome(body: bytes, rows: List[Waiting]) -> Optional[Outcome]:
    """Match Sentinel's answer with the rows that were sent.

    Args:
        body: The body of a 200.
        rows: The rows of that message.

    Returns:
        What happened to the rows, or None if the answer doesn't account for all of them.
    """
    try:
        answer = json.loads(body.decode("utf-8"))
        counted = int(answer["stored"]) + int(answer["known"])
        entries = [(str(entry["t"]), str(entry["reason"])) for entry in answer["refused"]]
    except (ValueError, LookupError, TypeError, ArithmeticError, RecursionError):
        return None
    reasons = dict(entries)
    if len(reasons) != len(entries) or counted + len(reasons) != len(rows):
        return None
    if not set(reasons) <= {iso(row.t) for row in rows}:
        return None
    refused: Dict[str, List[Waiting]] = {}
    done, early = [], 0
    for row in rows:
        reason = reasons.get(iso(row.t))
        if reason is None:
            done.append(row.t)
        elif reason == "future":
            early += 1
        else:
            refused.setdefault(reason, []).append(row)
    return Outcome(done, refused, early)


class Sender:
    """Empties the spool into Sentinel, one message at a time."""

    def __init__(
        self, spool: Spool, post: Callable[[bytes], Answer], now: Callable[[], float]
    ) -> None:
        """Set up a sender.

        Args:
            spool: Where the unsent rows are.
            post: Sends a message and returns the answer.
            now: Returns the time in seconds since 1970.
        """
        self._spool = spool
        self._post = post
        self._now = now
        self._rows = MAX_ROWS
        self._retry_s = FIRST_RETRY_S
        self._failures = 0
        self._last_status = 200

    def step(self) -> Optional[float]:
        """Send one message.

        Returns:
            The seconds to wait before the next one, or None to wait for a new row.
        """
        rows = self._spool.oldest(self._rows, MAX_CHARS)
        if not rows:
            return None
        head = {"format": FORMAT, "script": VERSION, "sent_at": iso(self._now())}
        # The rows are JSON text already.
        message = json.dumps(head)[:-1] + ', "rows": [' + ",".join(r.body for r in rows) + "]}"
        answer = self._post(message.encode("utf-8", "replace"))
        self._say_change(answer)
        return self._handle(answer, rows)

    def _say_change(self, answer: Answer) -> None:
        """Log an answer that differs from the one before."""
        if answer.status != self._last_status:
            why = f" ({answer.why})" if answer.why else ""
            LOG.warning(
                "Sentinel's answer changed from %d to %d%s", self._last_status, answer.status, why
            )
        self._last_status = answer.status

    def _handle(self, answer: Answer, rows: List[Waiting]) -> Optional[float]:
        """Act on an answer. Rows are kept unless the answer says what became of them."""
        if answer.status == 200:
            return self._take(answer.body, rows)
        if answer.status in {413, 422}:
            # Halving the message finds the row at fault, so that only it is set aside.
            self._rows = max(1, len(rows) // 2)
            if len(rows) > 1:
                return NEXT_MESSAGE_S
            LOG.error("Sentinel refused a single row with status %d", answer.status)
            self._spool.set_aside(rows, f"status {answer.status}")
            # A fault on Sentinel's side could refuse them all, so don't run through a backlog.
            return SLOW_RETRY_S
        if answer.status in {0, 429} or answer.status >= 500:
            self._failures += 1
            if self._failures >= FAILURES_BEFORE_HALVING:
                # The link may be too slow to deliver this much within Sentinel's limit.
                self._rows = max(1, len(rows) // 2)
            wait = max(self._retry_s, answer.retry_after_s or 0.0)
            self._retry_s = min(LONGEST_RETRY_S, self._retry_s * 2)
            return wait
        return SLOW_RETRY_S

    def _take(self, body: bytes, rows: List[Waiting]) -> Optional[float]:
        """Clear the rows that a 200 accounts for."""
        outcome = read_outcome(body, rows)
        if outcome is None:
            LOG.error("Sentinel's answer doesn't match the message, so its rows are kept")
            return SLOW_RETRY_S
        self._retry_s = FIRST_RETRY_S
        self._failures = 0
        self._rows = min(MAX_ROWS, self._rows * 2)
        self._spool.remove(outcome.done)
        for reason, refused in outcome.refused.items():
            LOG.error("Sentinel refused %d rows: %.100r", len(refused), reason)
            self._spool.set_aside(refused, reason)
        # Rows from a fast clock are tried again with the next new row.
        return None if outcome.early == len(rows) else NEXT_MESSAGE_S


def send_until(stop: threading.Event, new_row: threading.Event, sender: Sender) -> None:
    """Send rows until told to stop.

    Args:
        stop: Set when the program ends.
        new_row: Set when a row is added.
        sender: Does the sending.
    """
    while not stop.is_set():
        try:
            wait = sender.step()
        except Exception:
            # This thread must outlive any surprise, or the rows would pile up unseen.
            LOG.exception("sending failed")
            wait = LONGEST_RETRY_S
        if wait is not None:
            _ = stop.wait(wait)
            continue
        while not new_row.wait(1.0):
            if stop.is_set():
                return
        new_row.clear()
        # Spread the servers out, or they'd all post in the same second.
        _ = stop.wait(random.uniform(0, SPREAD_S))  # noqa: S311  not for security
