"""The host vitals script samples through a stall, keeps what it can't send, and loses no good row.

    cd ops/vitals && python -m pytest

The script runs on servers with Python 3.6, so this file has to run there too. The counters are
made up in the layout of the 3.10 and 6.12 kernels.
"""

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pytest

from host_vitals import facts as facts_module
from host_vitals.counters import Reading, compare, read_counters
from host_vitals.facts import SlowFacts, Space, describe_space, local_mounts
from host_vitals.minute import Minute, WaitingRequests, iso
from host_vitals.sampler import Clock, Sampler
from host_vitals.sender import (
    LONGEST_RETRY_S,
    NEXT_MESSAGE_S,
    SLOW_RETRY_S,
    Answer,
    Sender,
    make_post,
    read_outcome,
)
from host_vitals.settings import SettingsError, load
from host_vitals.spool import MAX_ASIDE, MAX_HELD, MAX_ROWS, Spool, Waiting

SCRIPT = Path(__file__).resolve().parent.parent
TOKEN = "t" * 40
T0 = 1798700400  # 2026-12-31T07:00:00Z, a whole minute

MOUNTSTATS = """device proc mounted on /proc with fstype proc
device nfsd mounted on /proc/fs/nfsd with fstype nfsd
device server:/export mounted on /data/a\\040b with fstype nfs4 statvers=1.1
\topts:\trw,vers=4.2
\tevents:\t1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27
\tbytes:\t10 20 0 0 {read} {write} 7 8
\tRPC iostats version: 1.1  p/v: 100003/4 (nfs)
\txprt:\ttcp 0 0 2 0 0 {sends} {replies} 0 1 0 2 3 4
\tper-op statistics
\t        NULL: 1 1 0 44 24 0 0 0 0
\t        READ: {ops} {sent} {timeouts} 1 2 {queue} {rtt} {total} 0
"""
DISKSTATS = """   7       0 loop0 1 1 1 1 1 1 1 1 1 1 1
   8       0 sda {reads} 0 {sectors} {ms} 0 0 0 0 0 {busy} {queue} 0 0 0 0 0 0
   8       1 sda1 5 0 5 5 5 0 5 5 0 5 5
 202       1 xvda1 {reads} 0 {sectors} {ms} 0 0 0 0 0 {busy} {queue}
 253       0 dm-0 5 0 5 5 5 0 5 5 0 5 5
"""
NETDEV = """Inter-|   Receive                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes packets errs drop
    lo: 9 9 0 0 0 0 0 0 9 9 0 0 0 0 0 0
  eth0:{rx} 9 {errs} 3 0 0 0 0 {tx} 9 0 0 0 0 0 0
docker0: 9 9 0 0 0 0 0 0 9 9 0 0 0 0 0 0
"""
MEMINFO = "MemTotal: 1000 kB\nMemAvailable: 250 kB\nSwapTotal: 0 kB\nDirty: 2048 kB\nOdd:\n"
SNMP = "Tcp: RtoAlgorithm RetransSegs InErrs\nTcp: 1 {} 0\n"


def write_proc(proc: Path, step: int, blocked: int = 0) -> None:
    """Write a proc tree whose counters have grown by a known amount for each step."""
    files = {
        "loadavg": f"{step}.5 1 1 2/345 99",
        "uptime": f"{1000 + step}.0 1",
        "meminfo": MEMINFO,
        "stat": f"cpu {100 * step} 0 {200 * step} {600 * step} {100 * step} 0 0 0 0 0\n"
        "cpu0 1 1\ncpu1 1 1\nprocs_blocked 3\n",
        "diskstats": DISKSTATS.format(
            reads=10 * step,
            sectors=20000 * step,
            ms=50 * step,
            busy=5000 * step,
            queue=2000 * step,
        ),
        "net/dev": NETDEV.format(rx=10**7 * step, tx=0, errs=step),
        "net/snmp": SNMP.format(7 * step),
        "net/rpc/nfsd": f"io {10**7 * step} 0\nrpc {100 * step} 0 0 0 0\n",
        "pressure/io": "some avg10=0 total={0}\nfull avg10=0 total={0}\n".format(5000000 * step),
        "self/mountstats": MOUNTSTATS.format(
            read=10**7 * step,
            write=0,
            sends=1000 + 100 * step,
            replies=100 * step,
            ops=100 * step,
            sent=102 * step,
            timeouts=step,
            queue=100 * step,
            rtt=400 * step,
            total=600 * step,
        ),
        "self/mounts": "/dev/sda1 / ext4 rw 0 0\nserver:/export /data/a nfs4 rw 0 0\n",
        "sys/kernel/random/boot_id": "boot-1\n",
        "1/stat": "1 (init) S 0",
        "12/stat": "12 (a) b (c) D 1",
        "13/stat": "13 (kworker/3:1-x) R 1",
        "14/stat": "",
    }
    for number in range(20, 20 + blocked):
        files[f"{number}/stat"] = f"{number} (find) D 1"
    for name, text in files.items():
        path = proc / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def proc(tmp_path: Path) -> Path:
    """A proc tree at step 1."""
    root = tmp_path / "proc"
    write_proc(root, 1)
    return root


@pytest.fixture
def spool(tmp_path: Path) -> Iterator[Spool]:
    """An empty spool on disk."""
    made = Spool(tmp_path / "unsent.sqlite")
    yield made
    made.close()


def body_at(t: int) -> str:
    """A small row for a minute."""
    return json.dumps({"t": iso(t)})


def fill(spool: Spool, count: int, start: int = T0) -> List[int]:
    """Add rows for consecutive minutes and return the minutes."""
    minutes = [start + 60 * index for index in range(count)]
    for t in minutes:
        spool.add(t, body_at(t))
    return minutes


def kept(spool: Spool) -> List[int]:
    """The minutes still waiting."""
    return [row.t for row in spool.oldest(MAX_ROWS + MAX_HELD, 1 << 40)]


def database(spool: Spool) -> sqlite3.Connection:
    """The spool's own connection, to make its file fail."""
    assert spool._db is not None
    return spool._db


def aside(path: Path) -> List[Tuple[int, str]]:
    """The minutes and reasons in the side table."""
    db = sqlite3.connect(str(path))
    try:
        return db.execute("SELECT t, reason FROM aside ORDER BY id").fetchall()
    finally:
        db.close()


# ---- counters


def test_two_readings_give_the_rates_between_them(proc: Path) -> None:
    before = read_counters(proc, 100.0)
    write_proc(proc, 2)
    sample = compare(before, read_counters(proc, 110.0))
    values = sample.values
    assert values["load1"] == 2.5
    assert values["tasks"] == 345
    assert values["cores"] == 2
    assert values["mem_used_pct"] == 75
    assert values["mem_dirty_mb"] == 2
    assert "swap_used_pct" not in values  # there is no swap
    assert values["cpu_user_pct"] == pytest.approx(10)
    assert values["cpu_system_pct"] == pytest.approx(20)
    assert values["cpu_iowait_pct"] == pytest.approx(10)
    assert values["psi_io_some_pct"] == pytest.approx(50)
    assert values["tcp_retrans_total"] == 7
    assert values["nfsd_calls_s"] == 10
    assert values["nfsd_read_mb_s"] == pytest.approx(1)
    assert set(sample.groups["disks"]) == {"sda", "xvda1"}
    disk = sample.groups["disks"]["sda"]
    assert disk["read_mb_s"] == pytest.approx(1.024)
    assert disk["read_ms"] == 5
    assert disk["busy_pct"] == 50
    assert disk["queue"] == pytest.approx(0.2)
    assert "write_ms" not in disk  # nothing was written
    assert set(sample.groups["network"]) == {"eth0"}
    assert sample.groups["network"]["eth0"]["rx_mb_s"] == pytest.approx(1)
    assert sample.groups["network"]["eth0"]["errors_total"] == 1
    assert set(sample.groups["nfs"]) == {"/data/a b"}
    nfs = sample.groups["nfs"]["/data/a b"]
    assert nfs["ops_s"] == 10
    assert nfs["read_mb_s"] == pytest.approx(1)
    assert nfs["rtt_ms"] == 4
    assert nfs["queue_ms"] == 1
    assert nfs["total_ms"] == 6
    assert nfs["retrans_total"] == 2
    assert nfs["timeouts_total"] == 1


def test_blocked_processes_are_counted_by_name(proc: Path) -> None:
    write_proc(proc, 1, blocked=3)
    (proc / "30").mkdir()
    (proc / "30" / "stat").write_text("30 (kworker/u8:2-flush) D 1")
    reading = read_counters(proc, 1.0)
    assert reading.blocked_names == {"a) b (c": 1, "find": 3, "kworker": 1}
    assert reading.levels["blocked"] == 5


def test_a_server_without_any_of_the_files_gives_an_empty_reading(tmp_path: Path) -> None:
    before = read_counters(tmp_path, 1.0)
    sample = compare(before, read_counters(tmp_path, 2.0))
    assert sample.values == {"blocked": 0.0}
    assert sample.groups == {"disks": {}, "nfs": {}, "network": {}}


def test_a_counter_reset_drops_only_that_device(proc: Path) -> None:
    write_proc(proc, 5)
    before = read_counters(proc, 1.0)
    write_proc(proc, 6)
    (proc / "self" / "mountstats").write_text(
        MOUNTSTATS.format(
            read=0, write=0, sends=1, replies=1, ops=1, sent=1, timeouts=0, queue=0, rtt=0, total=0
        )
    )
    sample = compare(before, read_counters(proc, 2.0))
    assert sample.groups["nfs"] == {}
    assert set(sample.groups["disks"]) == {"sda", "xvda1"}


def test_readings_out_of_order_are_refused(proc: Path) -> None:
    reading = read_counters(proc, 1.0)
    with pytest.raises(ValueError, match="after the first"):
        compare(reading, reading)


def nfs_reading(sends: int, replies: int, v4: int = 0) -> Reading:
    """A reading with nothing but one mount's requests."""
    counts = {"/m": {"sends": sends, "replies": replies, "v4": v4}}
    return Reading(0.0, {}, {}, {}, counts, {}, {})


def test_waiting_requests_ignore_an_old_difference_and_show_a_stall() -> None:
    waiting = WaitingRequests(keep=5)
    assert waiting.update(nfs_reading(25000, 500)) == {"/m": 0}
    assert waiting.update(nfs_reading(25100, 520)) == {"/m": 80}
    assert waiting.update(nfs_reading(25100, 600)) == {"/m": 0}
    # A reconnect leaves 40 requests that never get an answer, until they age out.
    after = [waiting.update(nfs_reading(25140 + n, 600 + n))["/m"] for n in range(6)]
    assert after == [40, 40, 40, 40, 40, 0]


def test_replies_to_an_nfs4_server_do_not_count_as_waiting() -> None:
    """One server showed 200 waiting requests on an idle mount, from readings 20 s apart."""
    sends = [6576, 6822, 6876, 6915, 7021, 7075, 7115, 7214, 7267, 7316]
    replies = [4259, 4487, 4528, 4565, 4664, 4709, 4746, 4837, 4887, 4928]
    waiting = WaitingRequests()
    seen = [waiting.update(nfs_reading(s, r, v4=1))["/m"] for s, r in zip(sends, replies)]
    assert seen == [0] * 10


def test_a_stall_on_an_nfs4_mount_shows_until_it_ends() -> None:
    waiting = WaitingRequests()
    _ = waiting.update(nfs_reading(1000, 900, v4=1))
    stalled = [waiting.update(nfs_reading(1000 + 5 * n, 900, v4=1))["/m"] for n in range(1, 101)]
    assert stalled == [5 * n for n in range(1, 101)]
    assert waiting.update(nfs_reading(1503, 1400, v4=1)) == {"/m": 0}


@pytest.mark.parametrize(("fstype", "v4"), [("nfs", 0), ("nfs4", 1)])
def test_the_version_of_a_mount_is_read(proc: Path, fstype: str, v4: int) -> None:
    text = MOUNTSTATS.replace("fstype nfs4", f"fstype {fstype}")
    (proc / "self" / "mountstats").write_text(re.sub(r"{\w+}", "1", text))
    assert read_counters(proc, 0.0).nfs["/data/a b"]["v4"] == v4


# ---- the minute


def play(
    proc: Path, times: List[float], steps: Optional[Callable[[int], None]] = None
) -> Tuple[Dict[str, Any], List[float], Sampler]:
    """Sample at the given clock times, 10 s apart in monotonic time."""
    rows: Dict[str, Any] = {}
    set_back: List[float] = []
    state = {"index": 0}
    clock = Clock(lambda: times[state["index"]], lambda: 1000.0 + 10 * state["index"])
    facts = SlowFacts(proc, lambda _path: Space(100, 50, 50, 0, 0), list)
    sampler = Sampler(
        proc,
        facts,
        clock,
        lambda t, body: rows.update({iso(t): json.loads(body)}),
        lambda _now, moved: set_back.append(moved),
    )
    for index in range(len(times)):
        state["index"] = index
        write_proc(proc, index + 1)
        if steps:
            steps(index)
        sampler.sample()
    return rows, set_back, sampler


def test_a_full_minute_has_six_samples(proc: Path) -> None:
    rows, set_back, _ = play(proc, [T0 - 10 + 10 * n for n in range(8)])
    assert list(rows) == [iso(T0)]
    row = rows[iso(T0)]
    assert row["n"] == 6
    assert row["boot_id"] == "boot-1"
    assert row["values"]["load1"] == [5.0, 7.5]
    assert row["values"]["tcp_retrans_total"] == 42
    assert row["values"]["cores"] == 2
    assert row["nfs"]["/data/a b"]["waiting"] == [0, 0]
    assert row["blocked_names"] == {"a) b (c": 1}
    assert not set_back


def test_a_clock_set_back_drops_the_open_minute_and_says_so(proc: Path) -> None:
    times = [T0, T0 + 10, T0 + 20, T0 - 270, T0 - 260, T0 - 250, T0 - 240]
    rows, set_back, _ = play(proc, [float(t) for t in times])
    assert set_back == [-300]
    assert list(rows) == [iso(T0 - 300)]


def test_a_clock_set_forward_keeps_the_open_minute(proc: Path) -> None:
    rows, set_back, _ = play(proc, [T0, T0 + 10.0, T0 + 600.0])
    assert set_back == [580]
    assert list(rows) == [iso(T0)]


def test_numbers_that_json_cannot_hold_are_left_out(proc: Path) -> None:
    before = read_counters(proc, 1.0)
    write_proc(proc, 2)
    sample = compare(before, read_counters(proc, 2.0))
    sample.values["load1"] = float("nan")
    sample.groups["disks"]["sda"]["queue"] = float("inf")
    minute = Minute(T0)
    minute.add(sample)
    row = minute.row("b", {})
    assert "load1" not in row["values"]
    assert "queue" not in row["disks"]["sda"]
    assert json.dumps(row, allow_nan=False)


def test_a_server_with_many_disks_sends_the_busiest(proc: Path) -> None:
    before = read_counters(proc, 1.0)
    write_proc(proc, 2)
    sample = compare(before, read_counters(proc, 2.0))
    for n in range(60):
        sample.groups["disks"][f"sd{n}"] = {"busy_pct": float(n)}
    minute = Minute(T0)
    minute.add(sample)
    row = minute.row("b", {})
    assert len(row["disks"]) == 16
    assert "sd59" in row["disks"]
    assert "sd3" not in row["disks"]
    assert row["values"]["disks_seen"] == 62


# ---- slow facts


def test_only_local_filesystems_are_ever_asked() -> None:
    mounts = [
        "/dev/sda1 / ext4 rw",
        "/dev/sda2 /var/lib/a\\040b xfs rw",
        "/dev/sda1 /bind/mount ext4 rw",
        "server:/export /net/store nfs rw",
        "/dev/sdb1 /net/store/disk ext4 rw",
        "auto /auto autofs rw",
        "/dev/sdc1 /auto/disk ext4 rw",
        "tmpfs /run tmpfs rw",
        "overlay /var/lib/docker/x overlay rw",
        "short line",
    ]
    assert local_mounts("\n".join(mounts)) == ["/", "/var/lib/a b"]


def test_used_space_is_counted_as_df_does() -> None:
    # 5 of 100 are reserved for root, so 50 used of 95 reachable.
    assert describe_space(Space(100, 50, 45, 200, 50)) == {
        "free_gb": 0.0,
        "used_pct": 52.6,
        "inodes_pct": 75.0,
    }
    assert describe_space(Space(0, 0, 0, 0, 0)) == {"free_gb": 0.0}


def test_a_disk_that_never_answers_does_not_stop_the_rows(proc: Path) -> None:
    release = threading.Event()

    def hang(_path: str) -> Space:
        assert release.wait(30)
        return Space(1, 1, 1, 1, 1)

    facts = SlowFacts(proc, hang, list)
    helper = threading.Thread(target=facts.refresh, daemon=True)
    helper.start()
    rows: List[str] = []
    ticks = iter(range(100))
    now = {"t": float(T0)}
    clock = Clock(lambda: now["t"], lambda: float(next(ticks)))
    sampler = Sampler(proc, facts, clock, lambda _t, body: rows.append(body), lambda _n, _m: None)
    for step in range(1, 9):
        now["t"] = T0 + 10.0 * step
        write_proc(proc, step)
        sampler.sample()
    assert len(rows) == 1
    assert "filesystems" not in json.loads(rows[0])
    release.set()
    helper.join(10)
    assert not helper.is_alive()


def test_old_facts_are_not_repeated_as_if_true(proc: Path) -> None:
    now = {"t": 0.0}
    facts = SlowFacts(proc, lambda _p: Space(10, 5, 5, 0, 0), lambda: ["x"] * 20, lambda: now["t"])
    assert facts.latest() == {}
    facts.refresh()
    assert len(facts.latest()["failed_units"]) == 10
    now["t"] = 901.0
    assert facts.latest() == {}


def test_a_systemctl_that_hangs_is_given_up(tmp_path: Path, monkeypatch: Any) -> None:
    fake = tmp_path / "systemctl"
    fake.write_text("#!/bin/sh\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setattr(facts_module, "FAILED_UNITS", (str(fake),))
    monkeypatch.setattr(facts_module, "SYSTEMCTL_TIMEOUT_S", 0.3)
    assert facts_module.ask_failed_units() is None


def test_failed_units_are_read_with_and_without_the_dot(tmp_path: Path, monkeypatch: Any) -> None:
    fake = tmp_path / "systemctl"
    fake.write_text("#!/bin/sh\necho 'a.service loaded failed failed A'\necho '● b.service x'\n")
    fake.chmod(0o755)
    monkeypatch.setattr(facts_module, "FAILED_UNITS", (str(fake),))
    assert facts_module.ask_failed_units() == ["a.service", "b.service"]


# ---- the spool


def test_rows_survive_a_restart_and_the_first_of_a_minute_stays(tmp_path: Path) -> None:
    path = tmp_path / "unsent.sqlite"
    first = Spool(path)
    first.add(T0, "first")
    first.add(T0, "second")
    first.close()
    again = Spool(path)
    assert again.oldest(10, 1000) == [Waiting(T0, "first")]
    again.close()


def test_the_spool_drops_the_oldest_rows_when_full(spool: Spool, monkeypatch: Any) -> None:
    monkeypatch.setattr("host_vitals.spool.MAX_ROWS", 5)
    minutes = fill(spool, 8)
    assert kept(spool) == minutes[3:]


def test_oldest_keeps_to_its_limits(spool: Spool) -> None:
    minutes = fill(spool, 5)
    size = len(body_at(T0))
    assert [row.t for row in spool.oldest(3, 10**6)] == minutes[:3]
    assert [row.t for row in spool.oldest(9, 2 * size)] == minutes[:2]
    assert [row.t for row in spool.oldest(9, 1)] == minutes[:1]


def test_a_damaged_file_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "unsent.sqlite"
    path.write_bytes(b"not a database, " * 500)
    spool = Spool(path)
    _ = fill(spool, 2)
    assert len(kept(spool)) == 2
    spool.close()
    assert (tmp_path / "unsent.sqlite.damaged").exists()


def test_a_full_disk_keeps_rows_in_memory_and_sends_each_once(spool: Spool) -> None:
    _ = fill(spool, 3)
    pages = database(spool).execute("PRAGMA page_count").fetchone()[0]
    database(spool).execute(f"PRAGMA max_page_count = {pages}")
    late = T0 + 600
    spool.add(late, "x" * 20000)
    assert kept(spool)[-1] == late
    for n in range(1, MAX_HELD + 10):
        spool.add(late + 60 * n, "x" * 20000)
    assert len(spool._held) == MAX_HELD
    database(spool).execute("PRAGMA max_page_count = 100000")
    spool.add(late + 60 * 2000, "back")
    assert not spool._held
    assert len(kept(spool)) == 3 + MAX_HELD + 1


def test_a_row_that_cannot_be_deleted_is_not_sent_again(spool: Spool) -> None:
    minutes = fill(spool, 3)
    database(spool).execute("PRAGMA query_only = 1")
    spool.remove(minutes[:2])
    assert kept(spool) == minutes[2:]
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 6000, "new")
    assert kept(spool) == [minutes[2], T0 + 6000]
    assert database(spool).execute("SELECT count(*) FROM waiting").fetchone()[0] == 2


def test_a_folder_that_cannot_be_written_still_gives_a_working_spool(tmp_path: Path) -> None:
    spool = Spool(tmp_path / "missing" / "unsent.sqlite")
    _ = fill(spool, 2)
    assert len(kept(spool)) == 2
    spool.close()


def test_rows_from_the_future_are_set_aside(spool: Spool, tmp_path: Path) -> None:
    minutes = fill(spool, 5)
    spool.clock_set_back(minutes[2] + 5)
    assert kept(spool) == minutes[:3]
    assert aside(tmp_path / "unsent.sqlite") == [(t, "clock set back") for t in minutes[3:]]


def test_rows_set_aside_by_a_clock_that_was_behind_come_back(spool: Spool, tmp_path: Path) -> None:
    minutes = fill(spool, 5)
    spool.set_aside([Waiting(minutes[0], "b")], "bad number")
    spool.clock_set_back(T0 - 10**8)
    assert kept(spool) == []
    # The minute that is open now stays aside, since it gets a row of its own.
    spool.clock_set_forward(T0 - 10**8 + 30, minutes[4] + 20)
    assert kept(spool) == minutes[1:4]
    reasons = [(minutes[0], "bad number"), (minutes[4], "clock set back")]
    assert aside(tmp_path / "unsent.sqlite") == reasons


def test_the_side_table_has_a_limit(spool: Spool, tmp_path: Path) -> None:
    rows = [Waiting(n, "b") for n in range(MAX_ASIDE + 50)]
    with database(spool):
        database(spool).executemany("INSERT INTO waiting VALUES (?, ?)", rows)
    spool.set_aside(rows, "r")
    assert kept(spool) == []
    found = aside(tmp_path / "unsent.sqlite")
    assert len(found) == MAX_ASIDE
    assert found[-1][0] == MAX_ASIDE + 49


# ---- answers


def accept(message: bytes) -> Answer:
    """Answer as Sentinel does when it stores all rows."""
    rows = json.loads(message.decode("utf-8"))["rows"]
    body = {"stored": len(rows), "known": 0, "refused": [], "now": iso(T0)}
    return Answer(200, json.dumps(body).encode("utf-8"))


def test_a_backlog_goes_out_in_order_and_stops(spool: Spool) -> None:
    minutes = fill(spool, 150)
    sent: List[str] = []

    def post(message: bytes) -> Answer:
        parsed = json.loads(message.decode("utf-8"))
        assert parsed["format"] == 1
        assert parsed["sent_at"] == iso(T0)
        assert len(parsed["rows"]) <= 60
        sent.extend(row["t"] for row in parsed["rows"])
        return accept(message)

    sender = Sender(spool, post, lambda: float(T0))
    waits = [sender.step() for _ in range(4)]
    assert waits == [NEXT_MESSAGE_S] * 3 + [None]
    assert sent == [iso(t) for t in minutes]
    assert kept(spool) == []


@pytest.mark.parametrize("status", [301, 400, 401, 403, 404, 409, 418])
def test_an_answer_for_a_person_keeps_the_rows(spool: Spool, status: int) -> None:
    minutes = fill(spool, 3)
    sender = Sender(spool, lambda _m: Answer(status), time.time)
    assert sender.step() == SLOW_RETRY_S
    assert kept(spool) == minutes


@pytest.mark.parametrize("status", [0, 429, 500, 502, 503])
def test_a_busy_sentinel_is_asked_less_and_less(spool: Spool, status: int) -> None:
    minutes = fill(spool, 3)
    answers = {"status": status}
    sender = Sender(
        spool, lambda m: accept(m) if answers["status"] == 200 else Answer(status), time.time
    )
    waits = [sender.step() for _ in range(9)]
    assert waits[:3] == [5, 10, 20]
    assert waits[-1] == LONGEST_RETRY_S
    assert kept(spool) == minutes
    answers["status"] = 200
    assert sender.step() == NEXT_MESSAGE_S
    _ = fill(spool, 1, T0 + 6000)
    answers["status"] = status
    assert sender.step() == 5


def test_retry_after_is_followed(spool: Spool) -> None:
    _ = fill(spool, 1)
    assert Sender(spool, lambda _m: Answer(503, b"", 90.0), time.time).step() == 90


def test_too_large_halves_the_message_and_loses_only_the_large_row(
    spool: Spool, tmp_path: Path
) -> None:
    minutes = fill(spool, 8)
    large = iso(minutes[3])

    def post(message: bytes) -> Answer:
        rows = json.loads(message.decode("utf-8"))["rows"]
        return Answer(413) if large in [row["t"] for row in rows] else accept(message)

    sender = Sender(spool, post, time.time)
    for _ in range(40):
        if sender.step() is None:
            break
    assert kept(spool) == []
    assert aside(tmp_path / "unsent.sqlite") == [(minutes[3], "status 413")]


def test_an_unreadable_message_is_set_aside_slowly(spool: Spool, tmp_path: Path) -> None:
    _ = fill(spool, 70)
    sender = Sender(spool, lambda _m: Answer(422), time.time)
    waits = [sender.step() for _ in range(8)]
    # 60, 30, 15, 7, 3, 1, and then one row every 10 minutes.
    assert waits == [NEXT_MESSAGE_S] * 5 + [SLOW_RETRY_S] * 3
    assert len(kept(spool)) == 67
    assert len(aside(tmp_path / "unsent.sqlite")) == 3


def refusing(reasons: Dict[str, str]) -> Callable[[bytes], Answer]:
    """Answer as Sentinel does when it refuses some rows."""

    def post(message: bytes) -> Answer:
        times = [row["t"] for row in json.loads(message.decode("utf-8"))["rows"]]
        refused = [{"t": t, "reason": reasons[t]} for t in times if t in reasons]
        body = {"stored": 0, "known": len(times) - len(refused), "refused": refused, "now": ""}
        return Answer(200, json.dumps(body).encode("utf-8"))

    return post


def test_refused_rows_go_aside_and_future_ones_wait(spool: Spool, tmp_path: Path) -> None:
    minutes = fill(spool, 4)
    post = refusing({iso(minutes[1]): "bad number", iso(minutes[3]): "future"})
    sender = Sender(spool, post, time.time)
    assert sender.step() == NEXT_MESSAGE_S
    assert kept(spool) == [minutes[3]]
    assert aside(tmp_path / "unsent.sqlite") == [(minutes[1], "bad number")]
    assert sender.step() is None  # only the future row is left, so wait for a new one


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<html>signed out</html>",
        b"\xff\xfe",
        b"[]",
        b"{}",
        b'{"stored": 1, "known": 0, "refused": []}',
        b'{"stored": 1, "known": 0, "refused": [{"t": "2020-01-01T00:00:00Z", "reason": "x"}]}',
        b'{"stored": null, "known": 2, "refused": []}',
        b'{"stored": 2, "known": 0, "refused": 7}',
        b"[" * 60000,
    ],
)
def test_a_200_that_does_not_add_up_keeps_the_rows(spool: Spool, body: bytes) -> None:
    minutes = fill(spool, 2)
    assert read_outcome(body, spool.oldest(9, 10**6)) is None
    assert Sender(spool, lambda _m: Answer(200, body), time.time).step() == SLOW_RETRY_S
    assert kept(spool) == minutes


# ---- HTTP


class Server:
    """A small HTTP server that records requests and gives set answers."""

    def __init__(self) -> None:
        self.answer: Callable[[bytes], Answer] = accept
        self.headers: Dict[str, str] = {}
        self.requests: List[Tuple[str, str, bytes]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                message = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, self.headers["Authorization"], message))
                answer = outer.answer(message)
                self.send_response(answer.status)
                for name, value in outer.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                _ = self.wfile.write(answer.body)

            do_GET = do_POST

            def log_message(  # type: ignore[explicit-override]  # typing.override needs 3.12
                self, *_args: Any
            ) -> None:
                """Stay quiet."""

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/api/vitals"
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()
        self.thread.join(10)


@pytest.fixture
def server() -> Iterator[Server]:
    """A server on this machine."""
    made = Server()
    yield made
    made.close()


def test_the_token_goes_in_the_header(server: Server) -> None:
    answer = make_post(server.url, TOKEN)(b'{"rows": []}')
    assert answer.status == 200
    assert server.requests[0][:2] == ("/api/vitals", "Bearer " + TOKEN)


def test_a_redirect_is_not_followed(server: Server) -> None:
    server.answer = lambda _m: Answer(302)
    server.headers = {"Location": server.url + "/elsewhere"}
    assert make_post(server.url, TOKEN)(b"{}").status == 302
    assert len(server.requests) == 1


def test_errors_carry_retry_after(server: Server) -> None:
    server.answer = lambda _m: Answer(503)
    server.headers = {"Retry-After": "7"}
    assert make_post(server.url, TOKEN)(b"{}") == Answer(503, b"", 7.0)
    server.headers = {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
    assert make_post(server.url, TOKEN)(b"{}").retry_after_s is None


def test_a_server_that_is_gone_gives_no_answer(server: Server) -> None:
    url = server.url
    server.close()
    assert make_post(url, TOKEN)(b"{}") == Answer(0, why="ConnectionRefusedError")
    server.http = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    server.thread = threading.Thread(target=server.http.serve_forever, daemon=True)
    server.thread.start()


# ---- settings and the whole program


def write_settings(folder: Path, url: str, mode: int = 0o440, token: str = TOKEN) -> Path:
    """Write a settings file with its token and state folder."""
    (folder / "state").mkdir(exist_ok=True)
    secret = folder / "token"
    if secret.exists():
        secret.unlink()
    secret.write_text(token + "\n")
    secret.chmod(mode)
    path = folder / "settings.ini"
    path.write_text(
        "[vitals]\nurl = {}\ntoken_file = {}\nstate_dir = {}\n".format(
            url, secret, folder / "state"
        )
    )
    return path


def test_good_settings_load(tmp_path: Path) -> None:
    settings = load(write_settings(tmp_path, "https://sentinel.example/api/vitals"))
    assert settings.token == TOKEN
    assert settings.state_dir == tmp_path / "state"


@pytest.mark.parametrize(
    "url", ["http://sentinel.example/x", "ftp://a/b", "https://", "https://u:p@a.example/", "x"]
)
def test_an_unsafe_url_is_refused(tmp_path: Path, url: str) -> None:
    with pytest.raises(SettingsError, match="https"):
        load(write_settings(tmp_path, url))


@pytest.mark.parametrize("end", [":port/v", ":99999/v", "/v?token=1", "/v#x"])
def test_an_address_that_would_be_misread_is_refused(tmp_path: Path, end: str) -> None:
    with pytest.raises(SettingsError, match="url"):
        load(write_settings(tmp_path, "https://a.example" + end))


def test_an_open_or_short_token_is_refused_without_showing_it(tmp_path: Path) -> None:
    url = "https://sentinel.example/api/vitals"
    with pytest.raises(SettingsError, match="0440") as open_file:
        load(write_settings(tmp_path, url, mode=0o444))
    with pytest.raises(SettingsError, match="32 or more") as short:
        load(write_settings(tmp_path, url, token="hunter2"))
    assert TOKEN not in str(open_file.value)
    assert "hunter2" not in str(short.value)


def test_missing_settings_are_named(tmp_path: Path) -> None:
    path = tmp_path / "settings.ini"
    with pytest.raises(SettingsError, match="can't read"):
        load(path)
    path.write_text("[vitals]\nurl = https://a.example/\n")
    with pytest.raises(SettingsError, match="token_file"):
        load(path)


def environment() -> Dict[str, str]:
    """The environment for a run of the program."""
    return dict(os.environ, PYTHONPATH=str(SCRIPT), PYTHONDONTWRITEBYTECODE="1")


def test_the_program_stops_on_bad_settings(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "host_vitals", "--config", str(tmp_path / "none.ini")],
        env=environment(),
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    assert done.returncode == 2
    assert b"can't read" in done.stderr


@pytest.mark.skipif(not Path("/proc/self/mountstats").exists(), reason="needs Linux's /proc")
def test_the_whole_program_sends_a_backlog_and_stops_on_a_signal(
    tmp_path: Path, server: Server
) -> None:
    settings = write_settings(tmp_path, server.url)
    spool = Spool(tmp_path / "state" / "unsent.sqlite")
    past = int(time.time()) // 60 * 60 - 6000
    _ = fill(spool, 3, past)
    _ = fill(spool, 1, past + 60000)  # from a clock that was ahead
    spool.close()
    program = subprocess.Popen(
        [sys.executable, "-m", "host_vitals", "--config", str(settings)],
        env=environment(),
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 20
    while not server.requests and time.monotonic() < deadline:
        _ = threading.Event().wait(0.05)
    program.send_signal(signal.SIGTERM)
    try:
        _, errors = program.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        program.kill()
        raise
    assert server.requests, "nothing was sent in 20 s"
    assert program.returncode == 0
    assert TOKEN.encode() not in errors
    rows = json.loads(server.requests[0][2].decode("utf-8"))["rows"]
    assert [row["t"] for row in rows] == [iso(past + 60 * n) for n in range(3)]
    path = tmp_path / "state" / "unsent.sqlite"
    assert aside(path) == [(past + 60000, "clock set back")]
