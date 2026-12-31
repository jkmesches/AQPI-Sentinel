"""Attacks on the parts that guard against the other attacks. Each test states an invariant."""

import socket
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from host_vitals import sender as sender_module
from host_vitals.minute import WaitingRequests
from host_vitals.sender import make_post
from host_vitals.spool import MAX_HELD, Spool
from tests.test_host_vitals import T0, TOKEN, aside, body_at, database, fill, kept, nfs_reading


@pytest.fixture
def spool(tmp_path: Path) -> Iterator[Spool]:
    made = Spool(tmp_path / "unsent.sqlite")
    yield made
    made.close()


def body_of(spool: Spool, t: int) -> List[str]:
    return [row.body for row in spool.oldest(20000, 1 << 40) if row.t == t]


@pytest.mark.parametrize("fault", ["readonly", "locked"])
def test_n1_a_clock_set_back_on_a_bad_disk_is_done_later(
    spool: Spool, tmp_path: Path, fault: str
) -> None:
    minutes = fill(spool, 5)
    database(spool).execute("PRAGMA busy_timeout = 50")
    other = sqlite3.connect(str(tmp_path / "unsent.sqlite"))
    if fault == "readonly":
        database(spool).execute("PRAGMA query_only = 1")
    else:
        other.execute("BEGIN IMMEDIATE")
    spool.clock_set_back(minutes[1])
    other.rollback()
    other.close()
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(minutes[0], body_at(minutes[0]))
    assert kept(spool) == minutes[:2], "rows from the future are still waiting to be sent"


def test_n2_a_restored_row_does_not_take_the_place_of_the_true_one(spool: Spool) -> None:
    spool.add(T0 + 600, "made while the clock was 10 minutes ahead")
    spool.clock_set_back(T0)  # corrected
    spool.clock_set_forward(T0 + 590, T0 + 610)  # a later step, into that true minute
    spool.add(T0 + 600, "true")
    assert body_of(spool, T0 + 600) == ["true"]


def test_a_new_row_is_kept_when_its_minute_was_refused_before(spool: Spool) -> None:
    spool.add(T0, "refused")
    database(spool).execute("PRAGMA query_only = 1")
    spool.set_aside(spool.oldest(1, 100), "bad")
    spool.add(T0, "new")
    assert body_of(spool, T0) == ["new"]
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 60, "next")
    assert body_of(spool, T0) == ["new"]


def test_held_rows_from_the_future_are_set_aside_too(spool: Spool, tmp_path: Path) -> None:
    database(spool).execute("PRAGMA query_only = 1")
    minutes = fill(spool, 3)
    spool.clock_set_back(minutes[0] + 1)
    assert kept(spool) == minutes[:1]
    spool.add(minutes[1], "true")
    assert body_of(spool, minutes[1]) == ["true"]
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(minutes[0], "again")
    assert body_of(spool, minutes[1]) == ["true"]
    assert [t for t, _ in aside(tmp_path / "unsent.sqlite")] == minutes[1:]


def test_n3_rows_from_a_fast_clock_stay_aside(spool: Spool) -> None:
    ahead = fill(spool, 3, T0 + 3600)  # true time was T0, the clock an hour ahead
    spool.clock_set_back(T0 + 1)
    spool.clock_set_forward(T0 + 86400, T0 + 86410)  # a small step, a day later
    assert not set(kept(spool)) & set(ahead), "false times are waiting to be sent"


@pytest.mark.parametrize("both", [True, False])
def test_rows_come_back_when_the_clock_steps_forward_on_a_bad_disk(
    spool: Spool, tmp_path: Path, both: bool
) -> None:
    """The backlog must not be stranded, whether one or both steps fall in the outage."""
    minutes = fill(spool, 5)
    if not both:
        spool.clock_set_back(T0 - 10**8)
    database(spool).execute("PRAGMA query_only = 1")
    if both:
        spool.clock_set_back(T0 - 10**8)
    spool.clock_set_forward(T0 - 10**8 + 30, T0 + 1000)
    assert kept(spool) == []
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 960, "new")
    assert kept(spool) == [*minutes, T0 + 960]
    assert aside(tmp_path / "unsent.sqlite") == []


def test_held_rows_come_back_too(spool: Spool) -> None:
    database(spool).execute("PRAGMA query_only = 1")
    minutes = fill(spool, 3)
    spool.clock_set_back(T0 - 10**8)
    spool.clock_set_forward(T0 - 10**8 + 30, T0 + 1000)
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 960, "new")
    assert kept(spool) == [*minutes, T0 + 960]


def test_a_clock_that_keeps_jumping_on_a_bad_disk_takes_little_memory(spool: Spool) -> None:
    minutes = fill(spool, 3)
    database(spool).execute("PRAGMA query_only = 1")
    for n in range(500):
        spool.clock_set_back(minutes[0] + 1)
        spool.clock_set_forward(minutes[0] + 1, minutes[0] + 2 + n % 3)
    assert len(spool._pending) == 1
    assert kept(spool) == minutes[:1]


def test_refused_rows_on_a_bad_disk_take_little_memory(spool: Spool, tmp_path: Path) -> None:
    on_disk = fill(spool, 20)
    database(spool).execute("PRAGMA query_only = 1")
    spool.set_aside(spool.oldest(20, 10**6), "bad")
    assert not any("{" in change.text for change in spool._pending)
    for n in range(MAX_HELD + 50):
        spool.add(T0 + 6000 + 60 * n, "held")
        spool.set_aside(spool.oldest(1, 100), "bad")
    assert sum(change.text == "held" for change in spool._pending) == MAX_HELD
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 10**6, "new")
    assert kept(spool) == [T0 + 10**6]
    found = [t for t, _ in aside(tmp_path / "unsent.sqlite")]
    assert found[:20] == on_disk
    assert len(found) == 20 + MAX_HELD


def test_a_long_outage_takes_little_memory(spool: Spool, monkeypatch: Any) -> None:
    """Rows go out all the while, and only the newest of what is left to do is kept."""
    monkeypatch.setattr("host_vitals.spool.MAX_PENDING", 100)
    old = fill(spool, 3)
    database(spool).execute("PRAGMA query_only = 1")
    spool.clock_set_back(old[1])
    for n in range(300):
        spool.add(T0 + 6000 + 60 * n, "sent")
        spool.remove([T0 + 6000 + 60 * n])
    assert len(spool._pending) == 100
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 10**6, "new")
    # The clock's change was kept, though it was the oldest.
    assert kept(spool) == [*old[:2], T0 + 10**6]


def test_a_folder_that_cannot_be_looked_at_counts_as_a_bad_disk(
    spool: Spool, monkeypatch: Any
) -> None:
    def fail(_path: Path) -> bool:
        raise PermissionError("no access")

    monkeypatch.setattr(Path, "exists", fail)
    for n in range(MAX_HELD + 10):
        spool.add(T0 + 60 * n, "held")
    assert len(spool._held) == MAX_HELD
    assert len(kept(spool)) == MAX_HELD


def test_n4_a_blocked_commit_does_not_copy_refused_rows(spool: Spool, tmp_path: Path) -> None:
    """Fails on Python 3.6 only, which leaves the transaction open after a failed commit."""
    database(spool).execute("PRAGMA busy_timeout = 50")
    _ = fill(spool, 2)
    reader = sqlite3.connect(str(tmp_path / "unsent.sqlite"))
    reader.execute("BEGIN")
    _ = reader.execute("SELECT * FROM waiting").fetchall()
    spool.set_aside(spool.oldest(1, 100), "bad")
    reader.rollback()
    reader.close()
    spool.add(T0 + 600, body_at(T0 + 600))
    assert aside(tmp_path / "unsent.sqlite") == [(T0, "bad")]


def test_n5_a_trickled_tls_handshake_is_cut(monkeypatch: Any) -> None:
    monkeypatch.setattr(sender_module, "QUIET_TIMEOUT_S", 0.5)
    monkeypatch.setattr(sender_module, "WHOLE_TIMEOUT_S", 0.5)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def trickle() -> None:
        conn, _ = listener.accept()
        _ = conn.recv(4096)
        try:
            conn.sendall(b"\x16\x03\x03\x3f\x00")  # a record of 16128 bytes follows
            for _n in range(20):
                time.sleep(0.3)
                conn.sendall(b"\x00")
        except OSError:
            pass
        conn.close()

    threading.Thread(target=trickle, daemon=True).start()
    start = time.monotonic()
    _ = make_post(f"https://127.0.0.1:{listener.getsockname()[1]}/v", TOKEN)(b"{}")
    listener.close()
    took = time.monotonic() - start
    assert took < 2.0, f"one post lasted {took:.1f} s with 0.5 s limits"


def test_n6_a_partial_stall_shows_for_ten_minutes() -> None:
    waiting = WaitingRequests()
    _ = waiting.update(nfs_reading(100, 100))
    # 40 requests hang while others on the same mount are still answered.
    seen = [waiting.update(nfs_reading(140 + n, 100 + n))["/m"] for n in range(1, 721)]
    assert seen.index(0.0) == 59


def test_n7_a_removed_database_is_made_again(spool: Spool, tmp_path: Path) -> None:
    _ = fill(spool, 2)
    (tmp_path / "unsent.sqlite").unlink()
    _ = fill(spool, 3, T0 + 600)
    assert (tmp_path / "unsent.sqlite").exists(), "rows stay in memory until a restart"
