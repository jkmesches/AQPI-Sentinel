"""More attacks on host_vitals: disk faults, threads, limits, and a week without Sentinel."""

import json
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Tuple

import pytest

from host_vitals import __main__ as program
from host_vitals import sender as sender_module
from host_vitals.counters import Sample, read_counters
from host_vitals.facts import SlowFacts, Space, local_mounts
from host_vitals.minute import Minute, WaitingRequests, fit, iso, minute_of
from host_vitals.sampler import Clock, Sampler
from host_vitals.sender import MAX_ANSWER_BYTES, Answer, Sender, make_post, send_until
from host_vitals.settings import Settings, SettingsError, load
from host_vitals.spool import Spool, Waiting
from tests.test_host_vitals import (
    NETDEV,
    T0,
    TOKEN,
    Server,
    accept,
    aside,
    body_at,
    database,
    environment,
    fill,
    kept,
    nfs_reading,
    write_proc,
    write_settings,
)

URL = "https://sentinel.example/api/vitals"


@pytest.fixture
def spool(tmp_path: Path) -> Iterator[Spool]:
    """An empty spool on disk."""
    made = Spool(tmp_path / "unsent.sqlite")
    yield made
    made.close()


@pytest.fixture
def server() -> Iterator[Server]:
    """A server on this machine."""
    made = Server()
    yield made
    made.close()


def wait_for(ready: Callable[[], bool], limit_s: float = 10.0) -> bool:
    """Wait until something is true, and tell whether it became so."""
    deadline = time.monotonic() + limit_s
    while not ready() and time.monotonic() < deadline:
        _ = threading.Event().wait(0.01)
    return ready()


# ---- the disk


def test_f15_a_refused_row_on_a_full_disk_is_not_dropped(spool: Spool, tmp_path: Path) -> None:
    spool.add(T0, body_at(T0))
    database(spool).execute("PRAGMA query_only = 1")
    spool.set_aside(spool.oldest(1, 100), "bad number")
    assert kept(spool) == []  # and it isn't sent again
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 60, body_at(T0 + 60))
    assert kept(spool) == [T0 + 60]
    assert aside(tmp_path / "unsent.sqlite") == [(T0, "bad number")]


def test_f16_a_commit_blocked_by_a_reader_recovers(spool: Spool, tmp_path: Path) -> None:
    database(spool).execute("PRAGMA busy_timeout = 100")
    _ = fill(spool, 1)
    path = str(tmp_path / "unsent.sqlite")
    reader = sqlite3.connect(path)
    reader.execute("BEGIN")
    _ = reader.execute("SELECT * FROM waiting").fetchall()
    spool.add(T0 + 600, body_at(T0 + 600))
    reader.rollback()
    spool.add(T0 + 660, body_at(T0 + 660))
    assert reader.execute("SELECT count(*) FROM waiting").fetchone()[0] == 3
    reader.close()


def test_a_reader_is_waited_for(spool: Spool) -> None:
    assert database(spool).execute("PRAGMA busy_timeout").fetchone()[0] == 2000


def test_a_file_damaged_while_running_is_replaced(spool: Spool, tmp_path: Path) -> None:
    _ = fill(spool, 50)
    spool.close()
    path = tmp_path / "unsent.sqlite"
    path.write_bytes(path.read_bytes()[:100] + b"\xff" * 20000)
    spool.add(T0 + 6000, "after")
    spool.add(T0 + 6060, "later")
    assert kept(spool)[-2:] == [T0 + 6000, T0 + 6060]
    assert (tmp_path / "unsent.sqlite.damaged").exists()


def test_the_log_names_the_kind_of_failure_and_never_its_text(spool: Spool, caplog: Any) -> None:
    _ = fill(spool, 1)
    why = "SSLCertVerificationError"
    _ = Sender(spool, lambda _message: Answer(0, why=why), time.time).step()
    assert caplog.messages == [f"Sentinel's answer changed from 200 to 0 ({why})"]


def damage_row(path: Path, letter: str) -> None:
    """Break the chain of pages that hold a long row made of one letter."""
    data = bytearray(path.read_bytes())
    inside = letter.encode() * 4000
    pages = [at for at in range(0, len(data), 4096) if data[at + 4 : at + 4004] == inside]
    assert pages
    data[pages[0] : pages[0] + 4] = b"\xff" * 4
    path.write_bytes(bytes(data))


def test_one_damaged_row_costs_only_itself(spool: Spool, tmp_path: Path) -> None:
    path = tmp_path / "unsent.sqlite"
    for n, letter in enumerate("abcde"):
        spool.add(T0 + 60 * n, letter * 11000)
    spool.set_aside([Waiting(T0 + 240, "")], "refused")
    spool.close()
    damage_row(path, "b")
    again = Spool(path)
    rows = [(row.t, row.body[:1], len(row.body)) for row in again.oldest(60, 1 << 30)]
    assert rows == [(T0 + 60 * n, "acd"[i], 11000) for i, n in enumerate((0, 2, 3))]
    again.add(T0 + 600, "new")
    assert kept(again) == [T0, T0 + 120, T0 + 180, T0 + 600]
    again.close()
    db = sqlite3.connect(str(path))
    assert db.execute("SELECT t, reason, length(body) FROM aside").fetchall() == [
        (T0 + 240, "refused", 11000)
    ]
    db.close()


@pytest.mark.parametrize("places", [(0.1, 0.9), (0.0, 0.9), (0.1, 1.0)])
def test_the_rows_between_two_damaged_pages_are_kept(
    spool: Spool, tmp_path: Path, places: Tuple[float, float]
) -> None:
    path = tmp_path / "unsent.sqlite"
    db = database(spool)
    with db:
        rows = [(T0 + 60 * n, "x" * 900) for n in range(400)]
        _ = db.executemany("INSERT INTO waiting VALUES (?, ?)", rows)
    spool.close()
    data = bytearray(path.read_bytes())
    leaves = [at for at in range(4096, len(data), 4096) if data[at] == 13 and data[at + 4]]
    for place in places:
        at = leaves[int(place * (len(leaves) - 1))]
        data[at : at + 8] = b"\xff" * 8
    path.write_bytes(bytes(data))
    left = kept(Spool(path))
    assert 385 < len(left) < 400


def test_damaged_table_definitions_do_not_stop_the_program(spool: Spool, tmp_path: Path) -> None:
    path = tmp_path / "unsent.sqlite"
    _ = fill(spool, 3)
    spool.close()
    data = path.read_bytes()
    assert data.count(b"CREATE TABLE aside") == 1
    path.write_bytes(data.replace(b"CREATE TABLE aside", b"\xff\xfe\xfdATE TABLE aside"))
    again = Spool(path)
    again.add(T0 + 6000, "new")
    assert kept(again)[-1] == T0 + 6000


@pytest.mark.parametrize(
    ("damaged", "left"),
    [
        (b"\x03\x00\x00abc", [(T0 + 60, "next")]),
        (b"\x03\x00\x13a\xffc", [(T0, "a\ufffdc"), (T0 + 60, "next")]),
    ],
    ids=["no text", "not UTF-8"],
)
def test_a_flipped_bit_in_a_row_does_not_stop_the_sending(
    spool: Spool, tmp_path: Path, damaged: bytes, left: List[Tuple[int, str]]
) -> None:
    path = tmp_path / "unsent.sqlite"
    spool.add(T0, "abc")
    spool.add(T0 + 60, "next")
    spool.close()
    data = path.read_bytes()
    assert data.count(b"\x03\x00\x13abc") == 1
    path.write_bytes(data.replace(b"\x03\x00\x13abc", damaged))
    assert Spool(path).oldest(60, 1000) == left


def test_a_row_of_another_type_does_not_stop_the_sending(spool: Spool) -> None:
    db = database(spool)
    with db:
        _ = db.executemany(
            "INSERT INTO waiting VALUES (?, ?)", [(T0, b"bytes"), (T0 + 60, 5), (T0 + 120, "text")]
        )
    assert spool.oldest(60, 1000) == [(T0, "bytes"), (T0 + 60, "5"), (T0 + 120, "text")]


def test_a_damaged_row_found_by_a_write_costs_only_itself(spool: Spool, tmp_path: Path) -> None:
    path = tmp_path / "unsent.sqlite"
    for n, letter in enumerate("abc"):
        spool.add(T0 + 60 * n, letter * 11000)
    spool.close()
    damage_row(path, "a")
    again = Spool(path)
    again.remove([T0])
    assert kept(again) == [T0 + 60, T0 + 120]


WEEK = """
import re, sys
from pathlib import Path
from host_vitals.spool import MAX_ROWS, Spool
path = Path(sys.argv[1])
spool = Spool(path)
rows = ((60 * n, "x" * 11000) for n in range(MAX_ROWS))
with spool._db:
    spool._db.executemany("INSERT INTO waiting VALUES (?, ?)", rows)
spool.clock_set_back(60 * 100)
spool.clock_set_forward(60 * 100, 60 * (MAX_ROWS + 1))
spool.add(60 * MAX_ROWS, "new")
left = spool._db.execute("SELECT count(*), min(t) FROM waiting").fetchone()
print(left, len(spool.oldest(60, 240000)))
# Not ru_maxrss, which a child takes over from its parent.
print(int(re.search(r"VmHWM:\\s*(\\d+)", Path("/proc/self/status").read_text()).group(1)) // 1024)
"""


def test_a_week_of_large_rows_fits_in_little_memory(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", WEEK, str(tmp_path / "week.sqlite")],
        env=environment(),
        stdout=subprocess.PIPE,
        timeout=60,
        check=True,
    )
    lines = done.stdout.decode().splitlines()
    assert lines[0] == "(10080, 60) 21"
    # The unit allows 64 MB, and the rows are 110 MB. Python alone takes about 15 MB, or 40 with
    # coverage measured.
    assert int(lines[1]) < 60


# ---- the threads


def run_program(
    monkeypatch: Any, proc: Path, settings: Settings, clock: Clock, until: Callable[[], bool]
) -> bool:
    """Run the main loop on a made-up proc tree at 100 times the pace."""
    monkeypatch.setattr(program, "PROC", proc)
    monkeypatch.setattr(program, "CLOCK", clock)
    monkeypatch.setattr(program, "SAMPLE_EVERY_S", 0.05)
    stop = threading.Event()
    main = threading.Thread(target=program.run, args=(settings, stop), daemon=True)
    main.start()
    done = wait_for(until)
    stop.set()
    main.join(10)
    assert not main.is_alive()
    return done


def test_the_last_minute_is_kept_at_the_end(tmp_path: Path, monkeypatch: Any) -> None:
    proc, state = tmp_path / "proc", tmp_path / "state"
    write_proc(proc, 1)
    state.mkdir()
    ticks: List[float] = []

    def monotonic() -> float:
        ticks.append(0.0)
        return 10.0 * len(ticks)

    settings = Settings("http://127.0.0.1:9/", TOKEN, state)
    assert run_program(
        monkeypatch, proc, settings, Clock(lambda: float(T0), monotonic), lambda: len(ticks) > 5
    )
    spool = Spool(state / "unsent.sqlite")
    assert kept(spool) == [T0]
    spool.close()


def test_the_running_program_handles_a_clock_set_back(tmp_path: Path, monkeypatch: Any) -> None:
    proc, state = tmp_path / "proc", tmp_path / "state"
    write_proc(proc, 1)
    state.mkdir()
    before = Spool(state / "unsent.sqlite")
    minutes = fill(before, 3, T0 - 120)
    before.close()
    seen = {"calls": 0}

    def now() -> float:
        seen["calls"] += 1
        return T0 + 10.0 if seen["calls"] < 12 else T0 - 100.0

    settings = Settings("http://127.0.0.1:9/", TOKEN, state)
    clock = Clock(now, time.monotonic)
    assert run_program(monkeypatch, proc, settings, clock, lambda: seen["calls"] > 16)
    found = aside(state / "unsent.sqlite")
    assert [t for t, _ in found] == minutes[1:]


def test_the_running_program_takes_rows_back_after_a_clock_behind(
    tmp_path: Path, monkeypatch: Any
) -> None:
    proc, state = tmp_path / "proc", tmp_path / "state"
    write_proc(proc, 1)
    state.mkdir()
    before = Spool(state / "unsent.sqlite")
    minutes = fill(before, 3, T0 - 600)
    before.close()
    seen = {"calls": 0}

    def now() -> float:
        seen["calls"] += 1
        return T0 - 10.0**7 if seen["calls"] < 12 else T0 + 10.0

    settings = Settings("http://127.0.0.1:9/", TOKEN, state)
    clock = Clock(now, time.monotonic)
    assert run_program(monkeypatch, proc, settings, clock, lambda: seen["calls"] > 16)
    after = Spool(state / "unsent.sqlite")
    assert set(minutes) <= set(kept(after))
    after.close()


def test_messages_grow_again_after_a_refusal(spool: Spool) -> None:
    _ = fill(spool, 200)
    sizes: List[int] = []
    statuses = [413, 413, 200, 200, 200]

    def post(message: bytes) -> Answer:
        sizes.append(message.count(b'"t"'))
        status = statuses[len(sizes) - 1]
        return accept(message) if status == 200 else Answer(status)

    sender = Sender(spool, post, time.time)
    for _ in statuses:
        _ = sender.step()
    assert sizes == [60, 30, 15, 30, 60]


def test_a_link_too_slow_for_a_large_message_gets_smaller_ones(spool: Spool) -> None:
    _ = fill(spool, 100)
    sizes: List[int] = []

    def slow_link(message: bytes) -> Answer:
        sizes.append(message.count(b'"t"'))
        return accept(message) if sizes[-1] <= 20 else Answer(503)

    sender = Sender(spool, slow_link, time.time)
    for _ in range(5):
        _ = sender.step()
    assert sizes == [60, 60, 60, 30, 15]
    assert len(kept(spool)) == 85


def test_the_disks_do_not_wait_for_systemd(proc_tree: Path) -> None:
    seen: List[Any] = []

    def units() -> List[str]:
        seen.append(facts.latest())
        return ["a.service"]

    facts = SlowFacts(proc_tree, lambda _p: Space(100, 50, 50, 0, 0), units)
    facts.refresh()
    assert "filesystems" in seen[0]
    assert "failed_units" not in seen[0]
    assert facts.latest()["failed_units"] == ["a.service"]


def test_a_sample_that_fails_does_not_end_the_loop() -> None:
    stop = threading.Event()
    tries: List[int] = []

    class Failing:
        def sample(self) -> None:
            tries.append(1)
            if len(tries) == 3:
                stop.set()
            raise ValueError("odd counter")

    program.sample_until(stop, Failing(), 0.01)  # type: ignore[arg-type]  # only sample() is used
    assert len(tries) == 3


def test_samples_keep_their_pace_and_are_not_caught_up_after_a_delay() -> None:
    stop = threading.Event()
    times: List[float] = []

    class Slow:
        def sample(self) -> None:
            times.append(time.monotonic())
            if len(times) == 2:
                _ = threading.Event().wait(0.5)
            if len(times) == 5:
                stop.set()

    program.sample_until(stop, Slow(), 0.1)  # type: ignore[arg-type]  # only sample() is used
    gaps = [after - before for before, after in zip(times, times[1:])]
    assert gaps[0] >= 0.09
    assert gaps[1] >= 0.5
    # One sample follows the delay at once, and then the pace is as before.
    assert gaps[2] >= 0.09
    assert gaps[3] >= 0.09


def start_sender(sender: Sender, stop: threading.Event, new_row: threading.Event) -> Any:
    """Run the sender's loop in a thread."""
    thread = threading.Thread(target=send_until, args=(stop, new_row, sender), daemon=True)
    thread.start()
    return thread


def test_a_new_row_wakes_the_sender(spool: Spool, monkeypatch: Any) -> None:
    monkeypatch.setattr(sender_module, "SPREAD_S", 0.01)
    monkeypatch.setattr(sender_module, "NEXT_MESSAGE_S", 0.01)
    stop, new_row = threading.Event(), threading.Event()
    thread = start_sender(Sender(spool, accept, time.time), stop, new_row)
    _ = threading.Event().wait(0.1)
    _ = fill(spool, 1)
    new_row.set()
    assert wait_for(lambda: kept(spool) == [])
    stop.set()
    thread.join(5)
    assert not thread.is_alive()


def test_the_sender_waits_between_tries(spool: Spool) -> None:
    calls: List[bytes] = []

    def busy(message: bytes) -> Answer:
        calls.append(message)
        return Answer(503)

    _ = fill(spool, 1)
    stop, new_row = threading.Event(), threading.Event()
    thread = start_sender(Sender(spool, busy, time.time), stop, new_row)
    assert wait_for(lambda: bool(calls))
    _ = threading.Event().wait(0.3)
    stop.set()
    thread.join(5)
    assert len(calls) == 1


def test_the_sender_spreads_its_messages(spool: Spool, monkeypatch: Any) -> None:
    asked: List[float] = []

    def uniform(low: float, high: float) -> float:
        asked.append(high)
        return low

    monkeypatch.setattr("random.uniform", uniform)
    stop, new_row = threading.Event(), threading.Event()
    new_row.set()
    thread = start_sender(Sender(spool, accept, time.time), stop, new_row)
    assert wait_for(lambda: bool(asked))
    stop.set()
    thread.join(5)
    assert asked[0] == 20


def test_the_helpers_outlive_a_surprise(proc_tree: Path, spool: Spool, monkeypatch: Any) -> None:
    monkeypatch.setattr(sender_module, "LONGEST_RETRY_S", 0.01)
    monkeypatch.setattr("host_vitals.facts.MINUTE_S", 0.01)
    calls: Dict[str, int] = {"post": 0, "units": 0}

    def surprise(name: str) -> Any:
        calls[name] += 1
        raise RuntimeError(name)

    _ = fill(spool, 1)
    stop = threading.Event()
    sender = Sender(spool, lambda _m: surprise("post"), time.time)
    facts = SlowFacts(proc_tree, lambda _p: Space(1, 1, 1, 1, 1), lambda: surprise("units"))
    threads = [
        start_sender(sender, stop, threading.Event()),
        threading.Thread(target=facts.refresh_until, args=(stop,), daemon=True),
    ]
    threads[1].start()
    assert wait_for(lambda: min(calls.values()) >= 3)
    stop.set()
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()


@pytest.fixture
def proc_tree(tmp_path: Path) -> Path:
    """A proc tree at step 1."""
    write_proc(tmp_path / "proc", 1)
    return tmp_path / "proc"


def test_systemctl_runs_only_once_in_five_minutes(proc_tree: Path) -> None:
    now = {"t": 1000.0}
    asked: List[float] = []

    def units() -> List[str]:
        asked.append(now["t"])
        return []

    facts = SlowFacts(proc_tree, lambda _p: Space(1, 1, 1, 1, 1), units, lambda: now["t"])
    for _ in range(11):
        facts.refresh()
        now["t"] += 60
    assert asked == [1000, 1300, 1600]


# ---- the network


def test_the_certificate_is_checked_and_the_connection_has_a_timeout(monkeypatch: Any) -> None:
    seen: Dict[str, Any] = {}

    class Refusing:
        sock = None

        def __init__(self, host: str, _port: Any, **options: Any) -> None:
            seen.update(options, host=host)

        def connect(self) -> None:
            raise OSError("refused")

        def close(self) -> None:
            """Nothing is open."""

    monkeypatch.setattr(sender_module, "HTTPSConnection", Refusing)
    assert make_post(URL, TOKEN)(b"{}") == Answer(0, why="OSError")
    assert seen["host"] == "sentinel.example"
    assert seen["timeout"] == 20
    assert seen["context"].verify_mode == ssl.CERT_REQUIRED
    assert seen["context"].check_hostname


def test_a_proxy_in_the_environment_is_not_used(monkeypatch: Any, server: Server) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.2)
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{listener.getsockname()[1]}")
    monkeypatch.delenv("no_proxy", raising=False)
    assert make_post(server.url, TOKEN)(b'{"rows": []}').status == 200
    with pytest.raises(socket.timeout):
        _ = listener.accept()
    listener.close()


def test_an_endless_answer_is_cut_and_a_long_wait_is_capped(server: Server) -> None:
    server.answer = lambda _m: Answer(200, b" " * (3 * MAX_ANSWER_BYTES))
    assert len(make_post(server.url, TOKEN)(b"{}").body) == MAX_ANSWER_BYTES
    server.answer = lambda _m: Answer(503)
    server.headers = {"Retry-After": "99999"}
    assert make_post(server.url, TOKEN)(b"{}").retry_after_s == 300


# ---- settings and names


def test_a_token_that_the_group_can_change_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="0440"):
        _ = load(write_settings(tmp_path, URL, mode=0o460))


def test_a_state_folder_must_be_a_full_path(tmp_path: Path, monkeypatch: Any) -> None:
    path = write_settings(tmp_path, URL)
    path.write_text(path.read_text().replace(str(tmp_path / "state"), "state"))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError, match="full path"):
        _ = load(path)


@pytest.mark.parametrize(
    "kind", ["nfs", "nfs4", "cifs", "smb3", "autofs", "fuse.sshfs", "ceph", "lustre", "afs", "9p"]
)
def test_nothing_below_a_remote_mount_is_asked(kind: str) -> None:
    text = f"/dev/a / ext4 rw\nserver:/x /far {kind} rw\n/dev/b /far/disk ext4 rw\n"
    assert local_mounts(text) == ["/"]


def test_virtual_cards_are_left_out(proc_tree: Path) -> None:
    line = "{}: 9 9 0 0 0 0 0 0 9 9 0 0 0 0 0 0\n"
    names = ["veth1", "br-0a", "virbr0", "vnet3", "cali1", "cni0", "flannel.1", "eno2"]
    text = NETDEV.format(rx=1, tx=1, errs=0) + "".join(map(line.format, names))
    (proc_tree / "net" / "dev").write_text(text)
    assert set(read_counters(proc_tree, 1.0).network) == {"eth0", "eno2"}


def test_a_row_has_all_its_parts(proc_tree: Path) -> None:
    facts = SlowFacts(proc_tree, lambda _p: Space(100, 50, 50, 10, 5), lambda: ["a.service"])
    facts.refresh()
    rows: List[Dict[str, Any]] = []
    now = {"t": float(T0)}
    sampler = Sampler(
        proc_tree,
        facts,
        Clock(lambda: now["t"], lambda: now["t"]),
        lambda _t, body: rows.append(json.loads(body)),
        lambda _n, _m: None,
    )
    for step in (1, 2):
        write_proc(proc_tree, step)
        sampler.sample()
        now["t"] += 10
    sampler.finish()
    row = rows[0]
    assert row["t"] == iso(T0)
    assert row["filesystems"] == {"/": {"free_gb": 0.0, "used_pct": 50.0, "inodes_pct": 50.0}}
    assert row["failed_units"] == ["a.service"]
    assert isinstance(row["reboot_needed"], bool)
    names = {"t", "boot_id", "n", "values", "disks", "nfs", "network", "blocked_names"}
    assert set(row) == names | {"filesystems", "failed_units", "reboot_needed"}


def test_a_mount_that_was_mounted_again_starts_from_nothing_waiting() -> None:
    waiting = WaitingRequests()
    assert waiting.update(nfs_reading(100, 100)) == {"/m": 0}
    assert waiting.update(nfs_reading(30, 10)) == {"/m": 0}
    assert waiting.update(nfs_reading(35, 10)) == {"/m": 5}


def test_two_clock_changes_on_a_bad_disk_keep_the_earlier_time(spool: Spool) -> None:
    minutes = fill(spool, 5)
    database(spool).execute("PRAGMA query_only = 1")
    spool.clock_set_back(minutes[1])
    spool.clock_set_back(minutes[3])
    assert kept(spool) == minutes[:2]


def test_long_mount_names_are_cut_to_what_sentinel_takes(proc_tree: Path) -> None:
    path = "/" + "m" * 300
    stats = proc_tree / "self" / "mountstats"
    stats.write_text(stats.read_text().replace("/data/a\\040b", path))
    (proc_tree / "self" / "mounts").write_text(f"/dev/sda1 {path} ext4 rw 0 0\n")
    asked: List[str] = []

    def space(where: str) -> Space:
        asked.append(where)
        return Space(10, 5, 5, 0, 0)

    facts = SlowFacts(proc_tree, space, list)
    facts.refresh()
    assert asked == [path]
    (short,) = facts.latest()["filesystems"]
    assert len(short) == 200
    assert short.startswith(path[:191] + "~")
    assert list(read_counters(proc_tree, 1.0).nfs) == [short]


def test_long_names_that_start_the_same_stay_apart(proc_tree: Path) -> None:
    paths = ["/" + "m" * 300 + end for end in "ab"]
    lines = [f"/dev/sd{n} {path} ext4 rw 0 0\n" for n, path in enumerate(paths)]
    (proc_tree / "self" / "mounts").write_text("".join(lines))
    stats = (proc_tree / "self" / "mountstats").read_text()
    both = [stats.replace("/data/a\\040b", path) for path in paths]
    (proc_tree / "self" / "mountstats").write_text("".join(both))
    facts = SlowFacts(proc_tree, lambda _p: Space(10, 5, 5, 0, 0), list)
    facts.refresh()
    assert len(facts.latest()["filesystems"]) == 2
    assert len(read_counters(proc_tree, 1.0).nfs) == 2


def test_a_filesystem_without_inodes_left_is_not_left_out(proc_tree: Path) -> None:
    lines = [f"/dev/sd{n} /fs{n} ext4 rw 0 0\n" for n in range(20)]
    (proc_tree / "self" / "mounts").write_text("".join(lines))
    sizes = {f"/fs{n}": Space(100, 50, 50, 100, 90) for n in range(19)}
    sizes["/fs19"] = Space(100, 99, 99, 100, 0)
    facts = SlowFacts(proc_tree, lambda path: sizes[path], list)
    facts.refresh()
    assert next(iter(facts.latest()["filesystems"])) == "/fs19"
    row = Minute(T0).row("b", facts.latest())
    assert row["values"]["filesystems_seen"] == 20
    assert "filesystems_seen" not in row


def counted(row: Dict[str, Any]) -> int:
    """The size of a row as Sentinel counts it."""
    return len(json.dumps({k: v for k, v in row.items() if k not in {"t", "n", "boot_id"}}))


@pytest.mark.parametrize("letter", ["m", "é", "\U0001f4be"])
def test_a_row_always_fits_what_sentinel_takes(letter: str) -> None:
    numbers = {f"measure_{n}": 12345.67 for n in range(8)}
    names = [f"{n:02d}" + letter * 198 for n in range(16)]
    groups = {group: {name: dict(numbers) for name in names} for group in ("disks", "network")}
    groups["nfs"] = {
        name: dict(numbers, waiting=9.0 if name == names[5] else 0.0, ops_s=float(n))
        for n, name in enumerate(names)
    }
    minute = Minute(T0)
    blocked = {letter * 15 + str(n): 1 for n in range(10)}
    minute.add(Sample(dict(numbers), groups, blocked))
    facts: Dict[str, Any] = {
        "filesystems": {name: {"used_pct": 50.0} for name in names},
        "failed_units": [letter * 90 + str(n) for n in range(10)],
        "reboot_needed": False,
    }
    row = minute.row("b", facts)
    assert counted(row) <= 16384
    assert names[5] in row["nfs"]
    assert names[0] in row["filesystems"]
    assert row["disks"]
    assert row["network"]
    assert row["values"]["disks_seen"] == 16
    assert len(facts["filesystems"]) == 16  # the caller's facts are as they were


def test_calm_mounts_go_before_those_with_waiting_requests() -> None:
    names = [f"{n:02d}" + "é" * 198 for n in range(14)]
    # The waiting mounts are the last ones, which would go first by their place alone.
    mounts = {name: {"ops_s": 0.0, "waiting": 0.0, "pad": 1.5} for name in names[:10]}
    mounts.update({name: {"ops_s": 0.0, "waiting": 3.0, "pad": 1.5} for name in names[10:]})
    fitted = fit({"t": "", "n": 6, "boot_id": "", "values": {}, "nfs": mounts})
    assert counted(fitted) <= 16384
    assert len(fitted["nfs"]) < 14
    assert set(names[10:]) <= set(fitted["nfs"])


def test_a_row_of_usual_size_keeps_all_its_items() -> None:
    minute = Minute(T0)
    disks = {f"sd{n}": {"busy_pct": float(n)} for n in range(16)}
    minute.add(Sample({"load1": 1.0}, {"disks": disks}, {}))
    row = minute.row("b", {})
    assert len(row["disks"]) == 16
    assert "disks_seen" not in row["values"]


def test_a_minute_that_keeps_coming_back_stops_at_sixty_samples() -> None:
    minute = Minute(T0)
    for _ in range(100):
        minute.add(Sample({"x_total": 1.0}, {}, {}))
    row = minute.row("b", {})
    assert row["n"] == 60
    assert row["values"]["x_total"] == 60


def test_minutes_start_on_the_minute() -> None:
    assert minute_of(T0 + 59.9) == T0
    assert iso(T0) == "2026-12-31T07:00:00Z"
