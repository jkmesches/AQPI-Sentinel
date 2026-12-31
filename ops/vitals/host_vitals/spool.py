"""Keep the rows that Sentinel hasn't stored yet, on this server's own disk."""

import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

LOG = logging.getLogger("host_vitals")

MAX_ROWS = 7 * 24 * 60
MAX_ASIDE = 1000
MAX_HELD = 360
MAX_PENDING = 20000
MINUTE_S = 60
BUSY_TIMEOUT_S = 2.0
CLOCK = "clock set back"
UNREADABLE = (sqlite3.DatabaseError, UnicodeDecodeError)

SCHEMA = """
CREATE TABLE IF NOT EXISTS waiting (t INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS aside (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t INTEGER NOT NULL, reason TEXT NOT NULL,
    body TEXT NOT NULL);
"""

ADD, DELETE, ASIDE, BACK, FORWARD = "add", "delete", "aside", "back", "forward"
# In SQL alone, since a week of rows is more than this program may hold in memory.
MOVE_ASIDE = "INSERT INTO aside (t, reason, body) SELECT t, ?, body FROM waiting WHERE "


class Waiting(NamedTuple):
    """One unsent row, with its minute in seconds since 1970 and its JSON text."""

    t: int
    body: str


class Change(NamedTuple):
    """One change to the file.

    An add has a minute and the row's text, an aside has a minute and the reason, and a delete
    has a minute. A clock set back has the time it was set to. A clock set forward has the time
    that it had reached, and the last minute that it jumped over.
    """

    kind: str
    t: float
    text: str = ""
    until: float = 0.0


def _write(db: sqlite3.Connection, change: Change) -> None:
    """Make one change in the file."""
    kind, t, text, until = change
    if kind == ADD:
        # If the minute is there already, the first row stays.
        db.execute("INSERT OR IGNORE INTO waiting VALUES (?, ?)", (t, text))
    elif kind == DELETE:
        db.execute("DELETE FROM waiting WHERE t = ?", (t,))
    elif kind == ASIDE:
        db.execute(MOVE_ASIDE + "t = ?", (text, t))
        db.execute("DELETE FROM waiting WHERE t = ?", (t,))
    elif kind == BACK:
        db.execute(MOVE_ASIDE + "t > ? ORDER BY t", (CLOCK, t))
        db.execute("DELETE FROM waiting WHERE t > ?", (t,))
    else:
        jumped = (CLOCK, t, until)
        db.execute(
            "INSERT OR IGNORE INTO waiting SELECT t, body FROM aside "
            "WHERE reason = ? AND t > ? AND t <= ? ORDER BY id",
            jumped,
        )
        # A row whose minute was taken stays aside.
        db.execute(
            "DELETE FROM aside WHERE reason = ? AND t > ? AND t <= ? AND EXISTS "
            "(SELECT 1 FROM waiting WHERE waiting.t = aside.t AND waiting.body = aside.body)",
            jumped,
        )


def _limit_tables(db: sqlite3.Connection) -> None:
    """Drop the oldest rows of a table that is over its limit."""
    db.execute(
        "DELETE FROM waiting WHERE t <= (SELECT t FROM waiting ORDER BY t DESC LIMIT 1 OFFSET ?)",
        (MAX_ROWS,),
    )
    # Rows moved because of the clock may come back, so they don't share the small limit.
    for of_clock, limit in ((0, MAX_ASIDE), (1, MAX_ROWS)):
        db.execute(
            "DELETE FROM aside WHERE (reason = ?) = ? AND id <= (SELECT id FROM aside "
            "WHERE (reason = ?) = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (CLOCK, of_clock, CLOCK, of_clock, limit),
        )


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_S, check_same_thread=False)
    # A damaged row must not stop the rest from being read. Sentinel will refuse it.
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return db


class Table(NamedTuple):
    """The statements that copy a table row by row, and the usual distance between its keys."""

    keys: Tuple[str, str]  # from the first and from the last
    read: str
    write: str
    step: int


# Damage can turn a text into another type, which the sender couldn't use.
TABLES = (
    Table(
        ("SELECT t FROM waiting ORDER BY t", "SELECT t FROM waiting ORDER BY t DESC"),
        "SELECT t, CAST(body AS TEXT) FROM waiting WHERE t = ?",
        "INSERT OR IGNORE INTO waiting VALUES (?, ?)",
        MINUTE_S,
    ),
    Table(
        ("SELECT id FROM aside ORDER BY id", "SELECT id FROM aside ORDER BY id DESC"),
        "SELECT id, t, CAST(reason AS TEXT), CAST(body AS TEXT) FROM aside WHERE id = ?",
        "INSERT OR IGNORE INTO aside VALUES (?, ?, ?, ?)",
        1,
    ),
)


def _possible_keys(db: sqlite3.Connection, table: Table) -> List[int]:
    """List a table's keys, and each one there may be between two parts that can't be read."""
    ends: List[Set[int]] = []
    for query in table.keys:
        ends.append(set())
        try:
            for (key,) in db.execute(query):
                ends[-1].add(key)
        except UNREADABLE as error:
            LOG.debug("part of a table can't be read: %s", error)
        else:
            return sorted(ends[-1])
    first, last = ends
    keys = first | last
    reach = table.step * MAX_ROWS
    if first:
        low = max(first)
        keys.update(range(low, min(last, default=low + reach), table.step)[:MAX_ROWS])
    if last:
        high = min(last)
        keys.update(range(high, max(first, default=high - reach), -table.step)[:MAX_ROWS])
    return sorted(keys)


def _copy_readable(damaged: sqlite3.Connection, db: sqlite3.Connection) -> int:
    """Copy the rows of a damaged file that can still be read, one at a time to save memory.

    Args:
        damaged: The damaged file.
        db: The new file, inside a transaction.

    Returns:
        How many rows were copied.
    """
    copied = 0
    for table in TABLES:
        for key in _possible_keys(damaged, table):
            try:
                row = damaged.execute(table.read, (key,)).fetchone()
            except UNREADABLE:
                continue
            if row is not None:
                copied += db.execute(table.write, row).rowcount
    return copied


class Spool:
    """The unsent rows, oldest first, and a side table for the rows that aren't sent.

    Both have a size limit that drops the oldest rows. A change goes into a list first, and the
    list is played into the file in one transaction. If the file can't be written, the list
    stays, and the next change tries all of it again in the same order. New rows can still be
    sent meanwhile, since that is when they matter most.
    """

    def __init__(self, path: Path) -> None:
        """Set up the spool. The file is opened, or tried again, with each change."""
        self._path = path
        self._lock = threading.Lock()
        self._pending: List[Change] = []
        # The adds in the list whose rows are still to be sent, by minute.
        self._held: Dict[int, Change] = {}
        self._failing = False
        self._db: Optional[sqlite3.Connection] = None
        with self._lock:
            self._catch_up()

    def _open(self) -> sqlite3.Connection:
        """Open the file and make sure the tables are there."""
        db = _connect(self._path)
        try:
            db.executescript(SCHEMA)
            _ = db.execute("SELECT count(*) FROM waiting").fetchone()
        except UnicodeDecodeError as error:
            # Python can't read the text of a damaged table definition.
            db.close()
            raise sqlite3.DatabaseError("the table definitions are damaged") from error
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _move_damaged(self, error: sqlite3.Error) -> None:
        """Move a damaged file out of the way, and start a new one with what can be read of it."""
        LOG.error("%s is damaged, starting a new one: %s", self._path, error)
        if self._db is not None:
            self._db.close()
            self._db = None
        aside = Path(str(self._path) + ".damaged")
        try:
            os.replace(str(self._path), str(aside))
        except OSError as again:
            LOG.warning("can't move the damaged file: %s", again)
            return
        damaged = _connect(aside)
        try:
            self._db = self._open()
            with self._db:
                copied = _copy_readable(damaged, self._db)
            LOG.warning("took over %d rows of the damaged file", copied)
        except sqlite3.Error as again:
            LOG.warning("can't take over the rows of the damaged file: %s", again)
            self._roll_back()
        finally:
            damaged.close()

    def _catch_up(self) -> None:
        """Play the pending changes into the file, or leave both as they are and go on."""
        for _attempt in range(2):
            try:
                if self._db is not None and not self._path.exists():
                    # Someone removed the file, and writes would go to the one that is gone.
                    self._db.close()
                    self._db = None
                if self._db is None:
                    self._db = self._open()
                with self._db:
                    for change in self._pending:
                        _write(self._db, change)
                    _limit_tables(self._db)
            except (sqlite3.OperationalError, OSError) as error:
                # Said once for each outage, since it would repeat each minute.
                if not self._failing:
                    LOG.warning("can't write %s: %s", self._path, error)
                self._failing = True
                self._roll_back()
                break
            except sqlite3.DatabaseError as error:
                self._move_damaged(error)
                continue
            if self._failing:
                LOG.warning("%s can be written again", self._path)
            self._failing = False
            self._pending.clear()
            self._held.clear()
            return
        self._limit_memory()

    def _roll_back(self) -> None:
        """End a transaction whose commit failed, which Python 3.6 leaves open."""
        try:
            if self._db is not None:
                self._db.rollback()
        except sqlite3.Error as error:
            LOG.debug("nothing to roll back: %s", error)

    def _limit_memory(self) -> None:
        """Drop the oldest of the pending changes once there are too many."""
        for t in sorted(self._held)[:-MAX_HELD]:
            self._forget(self._held.pop(t))
        settled = [
            change
            for change in self._pending
            if change.kind == ADD and self._held.get(int(change.t)) is not change
        ]
        for change in settled[:-MAX_HELD]:
            self._forget(change)
        # A forgotten delete or refusal only means that the row is sent once more. The clock's
        # changes stay, since their order decides which rows are true.
        spare = [change for change in self._pending if change.kind in {DELETE, ASIDE}]
        for change in spare[: max(0, len(self._pending) - MAX_PENDING)]:
            self._forget(change)

    def _forget(self, gone: Change) -> None:
        """Take one change out of the list. Equal ones are kept."""
        for index, change in enumerate(self._pending):
            if change is gone:
                del self._pending[index]
                return

    def add(self, t: int, body: str) -> None:
        """Keep a row. If its minute is there already, the first one stays.

        Args:
            t: The row's minute in seconds since 1970.
            body: The row as JSON text.
        """
        with self._lock:
            if t not in self._held:
                self._held[t] = Change(ADD, t, body)
                self._pending.append(self._held[t])
            self._catch_up()

    def oldest(self, limit: int, max_chars: int) -> List[Waiting]:
        """Return the oldest unsent rows.

        Args:
            limit: The most rows to return.
            max_chars: The most text to return. The first row comes back even if it is longer.

        Returns:
            The rows in order of time.
        """
        rows: List[Waiting] = []
        size = 0
        with self._lock:
            for row in self._read(limit):
                size += len(row.body)
                if len(rows) == limit or (rows and size > max_chars):
                    break
                rows.append(row)
        return rows

    def _read(self, limit: int) -> List[Waiting]:
        """Read enough of the oldest rows from the file and from memory.

        The rows in the file that a pending clock change moves are left out, even if a later one
        brings them back. They can be sent once the file has them in order.
        """
        settled = {change.t for change in self._pending if change.kind in {DELETE, ASIDE}}
        cutoff = min((change.t for change in self._pending if change.kind == BACK), default=1e18)
        found = {t: change.text for t, change in self._held.items()}
        for t, body in self._read_file(cutoff, limit + len(settled)):
            if t not in settled:
                found[t] = body
        return [Waiting(t, body) for t, body in sorted(found.items())]

    def _read_file(self, cutoff: float, limit: int) -> List[Waiting]:
        """Read the oldest rows in the file, up to a time."""
        query = "SELECT t, CAST(body AS TEXT) FROM waiting WHERE t <= ? ORDER BY t LIMIT ?"
        for _attempt in range(2):
            if self._db is None:
                break
            try:
                rows = self._db.execute(query, (cutoff, limit)).fetchall()
            except sqlite3.OperationalError as error:
                LOG.warning("can't read %s: %s", self._path, error)
                break
            except sqlite3.DatabaseError as error:
                # One bad row would keep all of the rows from being sent.
                self._move_damaged(error)
            else:
                if all(body is not None for _t, body in rows):
                    return [Waiting(*row) for row in rows]
                # SQLite skips an IS NOT NULL test, since the column can't be empty by definition.
                self._move_damaged(sqlite3.DatabaseError("a row has no text"))
        return []

    def remove(self, times: Iterable[int]) -> None:
        """Delete rows that Sentinel has.

        Args:
            times: Their minutes in seconds since 1970.
        """
        with self._lock:
            for t in times:
                if t in self._held:
                    # Its text isn't needed any more. The delete stays, since the file may have
                    # a row for the minute too.
                    self._forget(self._held.pop(t))
                self._pending.append(Change(DELETE, t))
            self._catch_up()

    def set_aside(self, rows: Iterable[Waiting], reason: str) -> None:
        """Move rows to the side table, where nothing sends them.

        Args:
            rows: The rows to move.
            reason: Why, for whoever looks at the table later.
        """
        # A reason comes from the network, and SQLite refuses half of a surrogate pair.
        plain = reason.encode("ascii", "backslashreplace").decode("ascii")[:100]
        with self._lock:
            for row in rows:
                _ = self._held.pop(row.t, None)
                self._pending.append(Change(ASIDE, row.t, plain))
            self._catch_up()

    def clock_set_back(self, now: float) -> None:
        """Set aside the rows stamped later than now, whose minutes haven't come yet.

        Args:
            now: The corrected time in seconds since 1970.
        """
        with self._lock:
            for t in [t for t in self._held if t > now]:
                del self._held[t]
            if self._pending and self._pending[-1].kind == BACK:
                now = min(now, self._pending.pop().t)
            self._pending.append(Change(BACK, now))
            self._catch_up()

    def clock_set_forward(self, before: float, now: float) -> None:
        """Take back the rows that were set aside only because the clock was behind.

        That is so for the minutes that the clock jumped over, since no other row was made in
        them. The minute that is open now gets a row of its own.

        Args:
            before: The time that the clock had reached, in seconds since 1970.
            now: The corrected time.
        """
        last = now - MINUTE_S
        if last <= before:
            return
        with self._lock:
            self._pending.append(Change(FORWARD, before, until=last))
            self._catch_up()

    def close(self) -> None:
        """Close the file."""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
