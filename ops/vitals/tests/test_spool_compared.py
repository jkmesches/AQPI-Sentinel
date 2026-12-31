"""A spool on a failing disk ends up with the same rows as one whose writes never fail.

    VITALS_SEEDS=2000 python -m pytest tests/test_spool_compared.py    # more seeds
    VITALS_SEED=17 python -m pytest tests/test_spool_compared.py       # one seed again

Random rows, sends, refusals, clock changes, and disk faults go to both spools alike.
"""

import os
import random
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from host_vitals.spool import Spool, Waiting
from tests.test_host_vitals import T0, database

GROUPS = 10
SEEDS = int(os.environ.get("VITALS_SEEDS", "300"))
Tables = Tuple[List[Tuple[int, str]], List[Tuple[int, str, str]]]


class Pair:
    """Two spools that get the same changes, one of them on a disk that fails at times."""

    def __init__(self, folder: Path) -> None:
        self.paths = [folder / "good.sqlite", folder / "bad.sqlite"]
        self.good, self.bad = (Spool(path) for path in self.paths)
        for spool in (self.good, self.bad):
            # Safe against a crash isn't needed here, and it takes most of the time.
            database(spool).execute("PRAGMA synchronous = OFF")
        self.log: List[str] = []

    def fault(self, on: bool) -> None:  # noqa: FBT001  a test helper with one meaning
        """Make the second disk fail or work."""
        self.log.append(f"fault {on}")
        database(self.bad).execute(f"PRAGMA query_only = {int(on)}")

    def both(self, name: str, *arguments: object) -> None:
        """Make the same change in both."""
        self.log.append(f"{name} {arguments}")
        for spool in (self.good, self.bad):
            getattr(spool, name)(*arguments)

    def sendable(self) -> List[Waiting]:
        """The rows that the second spool would send. The first must have each of them."""
        have: Dict[int, str] = dict(self.good.oldest(10**6, 1 << 40))
        rows = self.bad.oldest(10**6, 1 << 40)
        for row in rows:
            assert have.get(row.t) == row.body, f"{row} would be sent: {self.log}"
        return rows

    def tables(self) -> List[Tables]:
        """What the two files hold."""
        found = []
        for path in self.paths:
            db = sqlite3.connect(str(path))
            waiting = db.execute("SELECT t, body FROM waiting ORDER BY t").fetchall()
            aside = db.execute("SELECT t, reason, body FROM aside").fetchall()
            db.close()
            found.append((waiting, sorted(aside)))
        return found

    def close(self) -> None:
        """Close both files and remove them."""
        for spool, path in zip((self.good, self.bad), self.paths):
            spool.close()
            path.unlink()


def step(pair: Pair, rng: random.Random, now: float, number: int) -> float:
    """Make one random change and return the time after it."""
    kind = rng.choice(["row"] * 6 + ["send"] * 3 + ["refuse", "back", "forward", "nudge", "fault"])
    if kind == "row":
        now += 60
        pair.both("add", int(now // 60) * 60, f"row {number}")
    elif kind in {"send", "refuse"}:
        rows = pair.sendable()
        chosen = rng.sample(rows, min(len(rows), rng.randrange(1, 4)))
        if kind == "send":
            pair.both("remove", [row.t for row in chosen])
        else:
            pair.both("set_aside", chosen, rng.choice(["bad", "old"]))
    elif kind == "back":
        now -= rng.choice([2, 45, 120, 600, 1200])
        pair.both("clock_set_back", now)
    elif kind == "fault":
        pair.fault(rng.random() < 0.7)
    else:
        jump = rng.choice([90, 300, 900, 2400]) if kind == "forward" else rng.choice([2, 30])
        pair.both("clock_set_forward", now, now + jump)
        now += jump
    return now


def compare(folder: Path, seed: int) -> None:
    """Play one random history and compare the two files at the end."""
    rng = random.Random(seed)
    pair = Pair(folder)
    now = T0 + 7.0
    for number in range(rng.randrange(10, 90)):
        now = step(pair, rng, now, number)
        _ = pair.sendable()
    pair.fault(False)
    pair.both("add", T0 + 10**7, "last")
    good, bad = pair.tables()
    assert good == bad, f"seed {seed}: {pair.log}"
    pair.close()


@pytest.mark.parametrize("group", range(GROUPS))
def test_a_failing_disk_changes_nothing_in_the_end(tmp_path: Path, group: int) -> None:
    if "VITALS_SEED" in os.environ:
        if group == 0:
            compare(tmp_path, int(os.environ["VITALS_SEED"]))
        return
    for seed in range(group, SEEDS, GROUPS):
        compare(tmp_path, seed)


@pytest.fixture
def pair(tmp_path: Path) -> Pair:
    """Two empty spools."""
    return Pair(tmp_path)


def finish(pair: Pair) -> Tables:
    """Let the disk work again, and return what both files hold."""
    pair.fault(False)
    pair.both("add", T0 + 10**7, "last")
    good, bad = pair.tables()
    assert good == bad
    return bad


def test_small_steps_do_not_keep_the_real_correction_out(pair: Pair) -> None:
    for n in range(5):
        pair.both("add", T0 + 60 * n, f"row {n}")
    pair.fault(True)
    pair.both("clock_set_back", T0 - 10**6)
    for n in range(300):
        pair.both("clock_set_forward", T0 - 10**6 + 5 * n, T0 - 10**6 + 5 * n + 5)
    pair.both("clock_set_forward", T0 - 10**6 + 1500, T0 + 5000)
    waiting, aside = finish(pair)
    assert [body for _, body in waiting] == [f"row {n}" for n in range(5)] + ["last"]
    assert aside == []


def test_a_row_in_the_file_is_kept_when_its_minute_comes_twice(pair: Pair) -> None:
    pair.both("add", T0 + 60, "in the file")
    pair.fault(True)
    pair.both("clock_set_back", T0)
    pair.both("add", T0 + 60, "second")
    pair.both("clock_set_back", T0 + 1)
    pair.both("add", T0 + 60, "third")
    pair.both("remove", [T0 + 60])
    waiting, aside = finish(pair)
    assert [body for _, body in waiting] == ["last"]
    assert [body for _, _, body in aside] == ["in the file", "second"]


def test_a_row_whose_minute_was_taken_stays_aside(pair: Pair) -> None:
    pair.both("add", T0 + 60, "old")
    pair.both("clock_set_back", T0)
    pair.both("add", T0 + 60, "true")
    pair.both("clock_set_forward", T0, T0 + 600)
    waiting, aside = finish(pair)
    assert [body for _, body in waiting] == ["true", "last"]
    assert [body for _, _, body in aside] == ["old"]
