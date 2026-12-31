"""Attacks on host_vitals. Each test states an invariant.

    cd ops/vitals && python3 -B -m pytest tests/test_attacks.py -p no:cacheprovider

The fake /proc tree and helpers come from the project's own tests. Runs on Python 3.6 too.
"""

import json
import os
import random
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from socketserver import BaseRequestHandler, TCPServer, ThreadingMixIn
from typing import Any, List, Set

import pytest

from host_vitals import sender as sender_module
from host_vitals.counters import compare, read_counters
from host_vitals.facts import SlowFacts, Space
from host_vitals.minute import Minute, WaitingRequests, iso
from host_vitals.sampler import Clock, Sampler
from host_vitals.sender import Answer, Sender, make_post, send_until
from host_vitals.spool import MAX_ASIDE, Spool
from tests.test_host_vitals import (
    T0,
    TOKEN,
    accept,
    aside,
    body_at,
    database,
    fill,
    kept,
    nfs_reading,
    play,
    write_proc,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def proc(tmp_path: Path) -> Path:
    root = tmp_path / "proc"
    write_proc(root, 1)
    return root


@pytest.fixture
def spool(tmp_path: Path) -> Spool:
    return Spool(tmp_path / "unsent.sqlite")


def disk_line(in_flight: int, step: int) -> str:
    n = 1000 * step
    return f"8 0 sda {n} 0 {n} {n} {n} 0 {n} {n} {in_flight} {n} {n}\n"


# ---- falsified or lost data


def test_f1_a_disk_stays_in_the_sample_when_its_queue_shrinks(proc: Path) -> None:
    (proc / "diskstats").write_text(disk_line(40, 1))
    before = read_counters(proc, 0.0)
    (proc / "diskstats").write_text(disk_line(0, 2))
    assert "sda" in compare(before, read_counters(proc, 10.0)).groups["disks"]


def test_f2_a_long_stall_does_not_read_as_nothing_waiting() -> None:
    waiting = WaitingRequests()
    _ = waiting.update(nfs_reading(100, 100))
    # 40 requests hang for two hours, one reading each 10 s.
    seen = [waiting.update(nfs_reading(140, 100))["/m"] for _ in range(720)]
    assert seen[-1] == 40, f"waiting fell to {seen[-1]} after reading {seen.index(0.0)}"


def test_f3_duplicate_refusals_do_not_delete_the_unnamed_row(spool: Spool) -> None:
    minutes = fill(spool, 2)
    entry = {"t": iso(minutes[0]), "reason": "bad"}
    body = {"stored": 0, "known": 1, "refused": [entry, entry]}
    # stored + known + len(refused) is 3 for 2 rows, so this answer is not an account of them.
    body["known"] = 0
    body["stored"] = 1
    _ = Sender(spool, lambda _m: Answer(200, json.dumps(body).encode()), time.time).step()
    assert kept(spool) == minutes


@pytest.mark.parametrize("behind_s", [5 * 365 * 86400])
def test_f4_a_wrong_clock_at_start_does_not_destroy_the_backlog(
    spool: Spool, tmp_path: Path, behind_s: int
) -> None:
    with database(spool):
        database(spool).executemany(
            "INSERT INTO waiting VALUES (?, ?)",
            [(T0 + 60 * n, body_at(T0 + 60 * n)) for n in range(3000)],
        )
    spool.clock_set_back(T0 - behind_s)  # what run() does first
    total = len(kept(spool)) + len(aside(tmp_path / "unsent.sqlite"))
    assert total == 3000, f"{total} of 3000 rows left, side table limit {MAX_ASIDE}"


def test_f5_a_small_step_back_keeps_the_past_samples(proc: Path) -> None:
    # Five samples into a minute, NTP steps the clock back by 2 s. That minute is not the future.
    times = [T0, T0 + 10, T0 + 20, T0 + 30, T0 + 40, T0 + 48, T0 + 58, T0 + 68]
    rows, _, _ = play(proc, [float(t) for t in times])
    assert rows[iso(T0)]["n"] >= 5, "n={}".format(rows[iso(T0)]["n"])


def test_f6_a_stalled_mount_is_kept_when_there_are_many(proc: Path) -> None:
    before = read_counters(proc, 1.0)
    write_proc(proc, 2)
    sample = compare(before, read_counters(proc, 2.0))
    sample.groups["nfs"] = {f"/m{n}": {"ops_s": 1.0, "waiting": 0.0} for n in range(16)}
    sample.groups["nfs"]["/stalled"] = {"ops_s": 0.0, "waiting": 500.0}
    minute = Minute(T0)
    minute.add(sample)
    assert "/stalled" in minute.row("b", {})["nfs"]


def test_f7_a_lock_at_start_does_not_leave_the_spool_in_memory(
    tmp_path: Path, monkeypatch: Any
) -> None:
    path = tmp_path / "unsent.sqlite"
    first = Spool(path)
    fill(first, 3)
    first.close()
    other = sqlite3.connect(str(path))
    other.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr("host_vitals.spool.BUSY_TIMEOUT_S", 0.1)
    spool = Spool(path)
    other.rollback()
    spool.add(T0 + 600, body_at(T0 + 600))
    assert len(kept(spool)) == 4, "backlog invisible and new rows are not on disk"


def test_f8_one_unreadable_row_does_not_block_the_queue(spool: Spool) -> None:
    minutes = fill(spool, 3)
    with database(spool):
        database(spool).execute(
            "UPDATE waiting SET body = CAST(x'ff' AS TEXT) WHERE t = ?", minutes[:1]
        )
    assert kept(spool), "no row can be read, so nothing is ever sent"


# ---- a helper thread that dies or sticks


class Raw(ThreadingMixIn, TCPServer):
    daemon_threads = True


def raw_server(reply: Any) -> Raw:
    class Handler(BaseRequestHandler):
        def handle(  # type: ignore[explicit-override]  # typing.override needs 3.12
            self,
        ) -> None:
            self.request.settimeout(5)
            self.request.recv(65536)
            reply(self.request)

    server = Raw(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def http(status: str, headers: bytes = b"", body: bytes = b"") -> Any:
    head = b"HTTP/1.1 " + status.encode() + b"\r\nConnection: close\r\n" + headers
    head += b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
    return lambda sock: sock.sendall(head + body)


def one_step(spool: Spool, reply: Any) -> None:
    server = raw_server(reply)
    url = f"http://127.0.0.1:{server.server_address[1]}/v"
    try:
        _ = Sender(spool, make_post(url, TOKEN), time.time).step()
    finally:
        server.shutdown()
    server.server_close()


def refusal(reason: str) -> bytes:
    entry = '{"t": "%s", "reason": "%s"}' % (iso(T0), reason)
    return ('{"stored": 0, "known": 0, "refused": [' + entry + "]}").encode()


HOSTILE = {
    "infinite-count": http("200 OK", body=b'{"stored": 1e999, "known": 0, "refused": []}'),
    "retry-after-superscript": http("503 No", b"Retry-After: \xb2\r\n"),
    "bad-location": http("302 Found", b"Location: http://[\r\n"),
    "surrogate-reason": http("200 OK", body=refusal("\\ud800")),
}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_f9_no_answer_raises_out_of_the_sender(spool: Spool, tmp_path: Path, name: str) -> None:
    fill(spool, 1)
    one_step(spool, HOSTILE[name])
    refused = name == "surrogate-reason"
    assert kept(spool) == ([] if refused else [T0])
    assert aside(tmp_path / "unsent.sqlite") == ([(T0, "\\ud800")] if refused else [])


def test_f10_a_trickled_answer_is_given_up(spool: Spool, monkeypatch: Any) -> None:
    monkeypatch.setattr(sender_module, "WHOLE_TIMEOUT_S", 0.5)

    def trickle(sock: Any) -> None:
        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
        for _ in range(20):
            time.sleep(0.3)
            sock.sendall(b" ")

    fill(spool, 1)
    start = time.monotonic()
    one_step(spool, trickle)
    took = time.monotonic() - start
    assert took < 2.0, f"one post lasted {took:.1f} s with a 0.5 s timeout"


# ---- slow facts


FACTS_UNDER_C = """
import sys, threading
from pathlib import Path
from host_vitals.facts import SlowFacts
proc = Path(sys.argv[1])
facts = SlowFacts(proc, failed_units=lambda: [])
facts.refresh()
print(sorted(facts.latest()))
"""


def test_f11_a_mount_name_outside_ascii_does_not_end_the_facts(proc: Path) -> None:
    (proc / "self" / "mounts").write_bytes(b"/dev/sda1 /srv/donn\xc3\xa9es ext4 rw 0 0\n")
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "PYTHONPATH": str(ROOT)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if sys.version_info >= (3, 7):
        env.update(PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    done = subprocess.run(
        [sys.executable, "-c", FACTS_UNDER_C, str(proc)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-300:]


def test_f12_the_interpreter_does_not_look_under_home() -> None:
    """The home folder may be on a network mount, which would hang a start in a stall."""
    unit = (ROOT / "host-vitals.service").read_text()
    words = next(x for x in unit.splitlines() if x.startswith("ExecStart=")).split()
    flags = words[1 : words.index("-m")]
    env = {"HOME": "/home/host-vitals", "PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        # Not the test runner's venv, which turns the user site off by itself.
        [
            getattr(sys, "_base_executable", sys.executable),
            *flags,
            "-c",
            "import site,sys; print(site.ENABLE_USER_SITE)",
        ],
        env=env,
        stdout=subprocess.PIPE,
        timeout=30,
        check=True,
    )
    assert done.stdout.strip() == b"False", "user site under $HOME is searched"


@pytest.mark.parametrize("where", ["mount", "disk"])
def test_f13_no_null_character_is_sent(proc: Path, where: str) -> None:
    before = read_counters(proc, 0.0)
    for step in (1, 2):
        write_proc(proc, step)
        name = "self/mountstats" if where == "mount" else "diskstats"
        old, new = ("a\\040b", "a\\000b") if where == "mount" else ("sda ", "sd\x00 ")
        path = proc / name
        path.write_text(path.read_text().replace(old, new))
        if step == 1:
            before = read_counters(proc, 1.0)
    minute = Minute(T0)
    minute.add(compare(before, read_counters(proc, 2.0)))
    assert "\\u0000" not in json.dumps(minute.row("b", {}))


# ---- threads and random faults


def test_held_sampling_goes_on_while_the_sender_is_stuck(proc: Path, spool: Spool) -> None:
    release, stop, new_row = threading.Event(), threading.Event(), threading.Event()

    def stuck(message: bytes) -> Answer:
        assert release.wait(20)
        return accept(message)

    fill(spool, 1, T0 - 600)
    thread = threading.Thread(
        target=send_until, args=(stop, new_row, Sender(spool, stuck, time.time)), daemon=True
    )
    thread.start()
    now = [float(T0)]
    ticks = iter(range(100000))
    sampler = Sampler(
        proc,
        SlowFacts(proc),
        Clock(lambda: now[0], lambda: float(next(ticks))),
        spool.add,
        lambda _n, _m: None,
    )
    for step in range(1, 40):
        now[0] = T0 + 10.0 * step
        write_proc(proc, step)
        sampler.sample()
    assert len(kept(spool)) == 7
    stop.set()
    release.set()
    thread.join(10)


SEEDS = [int(os.environ["RT_SEED"])] if "RT_SEED" in os.environ else list(range(200))


def random_answer(rng: random.Random, times: List[str], stored: Set[str]) -> Answer:
    """An honest Sentinel with faults: it records what it stored or refused."""
    kind = rng.choice(["ok", "ok", "ok", "lost", "status", "junk", "refuse"])
    if kind == "status":
        return Answer(rng.choice([0, 301, 401, 409, 429, 500, 503]))
    if kind == "junk":
        return Answer(200, bytes(rng.randrange(256) for _ in range(rng.randrange(40))))
    bad = [t for t in times if kind == "refuse" and rng.random() < 0.3]
    # RT_REASONS=future leaves out refusals that go to the side table, which isolates F15.
    reasons = os.environ.get("RT_REASONS", "future,old").split(",")
    refused = [{"t": t, "reason": rng.choice(reasons)} for t in bad]
    fresh = [t for t in times if t not in stored and t not in bad]
    known = len(times) - len(fresh) - len(bad)
    stored.update(fresh)
    if kind == "lost":
        return Answer(0)
    body = {"stored": len(fresh), "known": known, "refused": refused}
    return Answer(200, json.dumps(body).encode())


@pytest.mark.parametrize("seed", SEEDS)
def test_held_random_disk_faults_lose_no_row(tmp_path: Path, seed: int) -> None:
    """Replay: RT_SEED=n. Invariant: each row is waiting, aside, or stored by the server."""
    rng = random.Random(seed)
    path = tmp_path / "unsent.sqlite"
    spool = Spool(path)
    stored: Set[str] = set()
    added: List[int] = []

    def post(message: bytes) -> Answer:
        times = [row["t"] for row in json.loads(message.decode())["rows"]]
        return random_answer(rng, times, stored)

    sender = Sender(spool, post, lambda: float(T0))
    for step in range(60):
        action = rng.choice(["add", "add", "send", "send", "readonly", "heal", "restart"])
        if action == "add" and len(added) < 50:
            added.append(T0 + 60 * step)
            spool.add(added[-1], body_at(added[-1]))
        elif action == "send":
            _ = sender.step()
        elif action in ("readonly", "heal"):
            database(spool).execute("PRAGMA query_only = {}".format(int(action == "readonly")))
        # What only memory holds, while the disk refuses, can't outlive a restart.
        elif action == "restart" and not spool._pending:
            spool.close()
            spool = Spool(path)
            sender = Sender(spool, post, lambda: float(T0))
    database(spool).execute("PRAGMA query_only = 0")
    spool.add(T0 + 10**6, body_at(T0 + 10**6))
    db = sqlite3.connect(str(path))
    refused = {iso(r[0]) for r in db.execute("SELECT t FROM aside")}
    db.close()
    waiting = {iso(t) for t in kept(spool)}
    lost = [t for t in map(iso, added) if t not in waiting | stored | refused]
    spool.close()
    assert not lost, f"seed {seed}: {lost}"


GARBAGE = [
    b"",
    b"-1",
    b"nan",
    b"inf",
    b"1e999",
    b"9" * 400,
    b"\x00",
    b"\xff",
    b"/",
    b":",
    b" ",
    b")",
]
FILES = [
    "loadavg",
    "uptime",
    "meminfo",
    "stat",
    "diskstats",
    "net/dev",
    "net/snmp",
    "net/rpc/nfsd",
    "self/mountstats",
]


@pytest.mark.parametrize("seed", SEEDS)
def test_held_random_proc_garbage_gives_valid_rows_or_a_caught_error(proc: Path, seed: int) -> None:
    rng = random.Random(seed)
    rows = []
    facts = SlowFacts(proc, lambda _p: Space(10, 5, 5, 1, 1), list)
    now = [float(T0)]
    ticks = iter(range(10**6))
    sampler = Sampler(
        proc,
        facts,
        Clock(lambda: now[0], lambda: float(next(ticks))),
        lambda _t, body: rows.append(body),
        lambda _n, _m: None,
    )
    for step in range(1, 16):
        write_proc(proc, step)
        for _ in range(rng.randrange(3)):
            path = proc / rng.choice(FILES)
            data = bytearray(path.read_bytes())
            at = rng.randrange(len(data) + 1)
            data[at : at + rng.randrange(8)] = rng.choice(GARBAGE)
            path.write_bytes(bytes(data))
        now[0] = T0 + 10.0 * step
        try:
            sampler.sample()
        except (OSError, ValueError, ArithmeticError, LookupError):
            pass  # what sample_until catches
    for body in rows:
        json.loads(body, parse_constant=lambda name: pytest.fail(f"seed {seed}: {name}"))


@pytest.mark.parametrize(
    ("name", "text"),
    [("loadavg", "1 1 1 5 9"), ("diskstats", "8 0 sda x 0 0 0 0 0 0 0 0 0 0")],
)
def test_f14_one_odd_file_does_not_stop_all_rows(proc: Path, name: str, text: str) -> None:
    rows = []
    now = [float(T0)]
    ticks = iter(range(1000))
    sampler = Sampler(
        proc,
        SlowFacts(proc),
        Clock(lambda: now[0], lambda: float(next(ticks))),
        lambda _t, body: rows.append(body),
        lambda _n, _m: None,
    )
    for step in range(1, 20):
        write_proc(proc, step)
        (proc / name).write_text(text)
        now[0] = T0 + 10.0 * step
        try:
            sampler.sample()
        except (OSError, ValueError, ArithmeticError, LookupError):
            pass
    assert rows
