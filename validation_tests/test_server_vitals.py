"""Server vitals without a database: the setting, the message, the averages, and the verdicts.

Run with pytest from the project root. The storage and the routes are in test_server_vitals_db.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: F401  # registers the checks first, avoiding a circular import
from backend.alarms.suppression import is_inconclusive
from backend.checks.server_vitals import ServerVitalsCheck
from backend.vitals import averages, health, message
from backend.vitals.averages import Sample, average, blocked_peaks, boots, bucket_of, points
from backend.vitals.health import Contact, MessageRate, judge
from backend.vitals.message import parse_message, parse_row
from backend.vitals.servers import Server, find_server, parse_servers

NOW = datetime(2026, 12, 31, 1, 1, 13, tzinfo=UTC)
MINUTE = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
ONE = timedelta(minutes=1)
ROOT = Path(__file__).resolve().parent.parent


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def row(t: datetime = MINUTE, **readings: Any) -> dict[str, Any]:
    return {
        "t": stamp(t),
        "n": 6,
        "boot_id": "boot-a",
        **(readings or {"values": {"load1": [1, 2]}}),
    }


def body(*rows: Any, **extra: Any) -> bytes:
    doc = {"format": 1, "script": "1.0", "sent_at": stamp(NOW), "rows": list(rows), **extra}
    return json.dumps(doc).encode()


def sample(minute: int, n: int = 6, boot: str | None = "a", **readings: Any) -> Sample:
    return Sample(MINUTE + minute * ONE, n, 1, boot, readings)


# --- the setting ----------------------------------------------------------


def test_servers_are_read_in_number_order_whatever_separates_them() -> None:
    text = f"12:gamma:{digest('c')},\n 3:alpha.lab:{digest('a').upper()}  7:beta_2:{digest('b')}"
    servers, problems = parse_servers(text)
    assert [(s.number, s.name, s.label) for s in servers] == [
        (3, "alpha.lab", "Server 3"),
        (7, "beta_2", "Server 7"),
        (12, "gamma", "Server 12"),
    ]
    assert problems == ()


def test_an_empty_setting_has_no_servers() -> None:
    assert parse_servers("  ,\n") == ((), ())


@pytest.mark.parametrize(
    "entry",
    [
        "alpha",
        f"alpha:{digest('a')}",
        f"0:alpha:{digest('a')}",
        f"1000:alpha:{digest('a')}",
        f"-1:alpha:{digest('a')}",
        f"\u0661:alpha:{digest('a')}",
        f"1::{digest('a')}",
        f"1:al/pha:{digest('a')}",
        "1:alpha:the-token-itself",
        f"1:alpha:{digest('a')}:x",
        f"1:alpha:{digest('a')[:-1]}",
    ],
)
def test_a_bad_entry_is_left_out_and_never_repeated_in_the_problem(entry: str) -> None:
    servers, problems = parse_servers(f"{entry},2:beta:{digest('b')}")
    assert [s.number for s in servers] == [2]
    assert problems == ("entry 1 is not number:name:sha256",)


@pytest.mark.parametrize(
    ("second", "shared"),
    [
        (f"1:beta:{digest('b')}", "number"),
        (f"2:ALPHA:{digest('b')}", "name"),
        (f"2:beta:{digest('a')}", "token"),
    ],
)
def test_entries_that_share_something_are_all_left_out(second: str, shared: str) -> None:
    servers, problems = parse_servers(f"1:alpha:{digest('a')},{second},9:other:{digest('z')}")
    assert [s.number for s in servers] == [9]
    assert problems == tuple(
        f"entry {place} has the same {shared} as another entry" for place in (1, 2)
    )


def test_a_token_finds_its_own_server_only() -> None:
    servers, _ = parse_servers(f"1:alpha:{digest('tok-a')} 2:beta:{digest('tok-b')}")
    found = find_server(servers, "tok-b")
    assert found is not None
    assert found.number == 2
    for wrong in ("", "tok-c", digest("tok-b"), "TOK-B", "tok-\udcff"):
        assert find_server(servers, wrong) is None


def test_a_server_never_prints_its_token_hash() -> None:
    assert digest("a") not in repr(Server(1, "alpha", digest("a")))


# --- the message ----------------------------------------------------------


def test_a_full_message_is_read() -> None:
    full: dict[str, Any] = {
        "values": {"load1": [8.1, 8.9], "blocked": [1, 14]},
        "disks": {"sda": {"read_ms": [0.4, 1.1]}},
        "filesystems": {"/": {"used_pct": 71.8}},
        "network": {"eno1": {"errors_total": 0}},
        "blocked_names": {"python3": 12},
        "failed_units": ["example.service"],
        "reboot_needed": False,
    }
    got = parse_message(body(row(**full)), NOW)
    assert (got.script, got.sent_at, got.repeated, got.refused) == ("1.0", NOW, 0, ())
    (only,) = got.rows
    assert (only.t, only.n, only.boot_id, only.data) == (MINUTE, 6, "boot-a", full)


def test_groups_this_version_does_not_know_are_kept() -> None:
    new: dict[str, Any] = {"zfs": {"tank": {"txg": {"sync_ms": [40, 900]}}}, "note": "x"}
    assert parse_row(row(**new), NOW).data == new


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (b"", message.MessageError),
        (b"<html>", message.MessageError),
        (b"\xff\xfe", message.MessageError),
        (b"[" * 100_000, message.MessageError),
        (b"1" * 5000, message.MessageError),
        (b"[]", message.MessageError),
        (b'{"rows": []}', message.MessageError),
        (b'{"format": "1", "rows": []}', message.MessageError),
        (b'{"format": true, "rows": []}', message.MessageError),
        (b'{"format": 1}', message.MessageError),
        (b'{"format": 1, "rows": {}}', message.MessageError),
        (b'{"format": 2, "rows": []}', message.UnknownFormatError),
        (body(*[row()] * 61), message.TooManyRowsError),
    ],
)
def test_a_message_that_cannot_be_read_is_refused_whole(raw: bytes, error: type[Exception]) -> None:
    with pytest.raises(message.MessageError) as caught:
        _ = parse_message(raw, NOW)
    assert type(caught.value) is error


def test_sixty_rows_and_none_are_both_messages() -> None:
    rows = [row(MINUTE - i * ONE) for i in range(60)]
    assert len(parse_message(body(*rows), NOW).rows) == 60
    assert parse_message(body(), NOW).rows == ()


def test_a_bad_row_is_refused_alone_with_its_place_and_time() -> None:
    late = MINUTE + timedelta(hours=1)
    got = parse_message(body(row(late), row(), "junk", {"t": 5}, row(MINUTE - ONE)), NOW)
    assert [r.t for r in got.rows] == [MINUTE, MINUTE - ONE]
    assert [(r.index, r.t, r.reason) for r in got.refused] == [
        (0, stamp(late), "future"),
        (2, None, "invalid"),
        (3, None, "bad_time"),
    ]


def test_a_second_row_for_a_minute_is_counted_and_dropped() -> None:
    got = parse_message(body(row(values={"a": 1}), row(values={"a": 2})), NOW)
    assert [r.data for r in got.rows] == [{"values": {"a": 1}}]
    assert got.repeated == 1


@pytest.mark.parametrize(
    ("t", "reason"),
    [
        (stamp(NOW + timedelta(minutes=2, seconds=-13)), None),
        ("2026-12-31T01:04:00Z", "future"),
        ("2026-12-23T01:02:00Z", None),
        ("2026-12-23T01:01:00Z", "old"),
        ("2026-12-31T01:00:01Z", "bad_time"),
        ("2026-12-31T01:00:00", "bad_time"),
        ("2026-12-31T01:00:00+00:00", "bad_time"),
        ("2026-13-31T01:00:00Z", "bad_time"),
        ("2026-12-31T25:00:00Z", "bad_time"),
        ("\u0662026-12-31T01:00:00Z", "bad_time"),
        (None, "bad_time"),
        (1798678800, "bad_time"),
    ],
)
def test_the_limits_on_a_rows_time(t: object, reason: str | None) -> None:
    item = {**row(), "t": t}
    if reason is None:
        assert stamp(parse_row(item, NOW).t) == t
    else:
        with pytest.raises(message.RowError, match=f"^{reason}$"):
            _ = parse_row(item, NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"n": 0},
        {"n": 61},
        {"n": 6.0},
        {"n": True},
        {"n": None},
        {"boot_id": 7},
        {"boot_id": "x" * 201},
        {"values": {"a": float("nan")}},
        {"values": {"a": [1, float("inf")]}},
        {"values": {"a": 10**400}},
        {"values": {"a": -1e19}},
        {"values": {"a": None}},
        {"values": {"a": [1, 2, 3]}},
        {"values": {"a": [1, "b"]}},
        {"values": {"a\x00": 1}},
        {"values": {"\ud800": 1}},
        {"values": {"a" * 201: 1}},
        {"note": "a\x00b"},
        {"note": "\ud800"},
        {"note": "x" * 201},
        {"failed_units": ["u"] * 11},
        {"failed_units": ["u\x00"]},
        {"deep": {"a": {"b": {"c": {"d": 1}}}}},
        {"blocked_names": {"find": "many"}},
        {"blocked_names": {"find": [1, 2]}},
        {"blocked_names": ["find"]},
    ],
)
def test_a_row_that_postgres_or_the_averages_would_choke_on_is_refused(
    change: dict[str, Any],
) -> None:
    raw = json.dumps({"format": 1, "rows": [{**row(), **change}]}).encode()
    got = parse_message(raw, NOW)
    assert [r.reason for r in got.refused] == ["invalid"]


@pytest.mark.parametrize(
    "change",
    [
        {"n": 1},
        {"n": message.MAX_SAMPLES},
        {"boot_id": "x" * message.MAX_TEXT_CHARS},
        {"values": {"a": [-message.MAX_NUMBER, message.MAX_NUMBER]}},
        {"values": {"a" * message.MAX_KEY_CHARS: 1}},
        {"failed_units": ["u"] * message.MAX_LIST},
    ],
)
def test_a_row_at_a_limit_is_stored(change: dict[str, Any]) -> None:
    got = parse_message(body({**row(), **change}), NOW)
    assert (len(got.rows), len(got.refused)) == (1, 0)


def test_a_row_exactly_as_old_or_as_early_as_allowed_is_stored() -> None:
    for t in (MINUTE - message.MAX_ROW_AGE, MINUTE + message.MAX_ROW_LEAD):
        assert parse_row(row(t), MINUTE).t == t


def test_the_limit_on_a_rows_size() -> None:
    big = {f"name{i:04}": [1.5, 2.5] for i in range(900)}
    with pytest.raises(message.RowError, match=r"^too_large$"):
        _ = parse_row(row(values=big), NOW)


def test_the_limit_on_a_rows_readings() -> None:
    most = {f"r{i}": 1 for i in range(message.MAX_READINGS)}
    assert parse_row(row(values=most), NOW).data == {"values": most}
    with pytest.raises(message.RowError, match=r"^too_large$"):
        _ = parse_row(row(values=most, net={"one_more": 1}), NOW)


def test_a_number_too_small_to_write_out_is_stored_as_zero() -> None:
    sent = {"a": 1e-320, "b": [1e-10, 1e-9], "c": -1e-300, "d": -0.5, "e": True}
    got = parse_row(row(values=sent, note="x", list=["u"]), NOW).data
    assert got["values"] == {"a": 0, "b": [0, 1e-9], "c": 0, "d": -0.5, "e": True}
    assert (got["note"], got["list"]) == ("x", ["u"])


@pytest.mark.parametrize("text", ["a\x00b", "\ud800", "x" * 201])
def test_text_that_cannot_be_stored_is_left_out_of_the_answer(text: str) -> None:
    raw = json.dumps({"format": 1, "script": text, "rows": [{**row(), "t": text}]}).encode()
    got = parse_message(raw, NOW)
    assert (got.script, got.refused[0].t) == ("", None)


@pytest.mark.parametrize("sent_at", [None, 5, "soon", "2026-12-31T01:01:13"])
def test_a_missing_send_time_costs_the_clock_offset_and_not_the_rows(sent_at: object) -> None:
    got = parse_message(body(row(), sent_at=sent_at, script=["x"]), NOW)
    assert (got.sent_at, got.script, len(got.rows)) == (None, "", 1)


def test_random_json_is_read_or_refused_and_never_raises_anything_else() -> None:
    rng = random.Random(148)
    scalars = [None, True, 0, -1, 2.5, 1e300, 10**30, "", "x", "\x00", "\ud800", stamp(MINUTE)]
    keys = ["t", "n", "boot_id", "values", "blocked_names", "failed_units", "x", ""]

    def value(depth: int) -> Any:  # bounded: depth stops it at 5
        kind = rng.random()
        if depth > 4 or kind < 0.5:
            return rng.choice(scalars)
        if kind < 0.7:
            return [value(depth + 1) for _ in range(rng.randrange(4))]
        return {rng.choice(keys): value(depth + 1) for _ in range(rng.randrange(5))}

    kept = 0
    for _ in range(3000):
        rows = [{**row(), rng.choice(keys): value(0)} for _ in range(rng.randrange(1, 4))]
        got = parse_message(json.dumps({"format": 1, "rows": rows}).encode(), NOW)
        assert len(got.rows) + got.repeated + len(got.refused) == len(rows)
        kept += len(got.rows)
        for r in got.rows:
            stored = json.dumps(r.data, allow_nan=False)
            assert "\\u0000" not in stored
            _ = average([Sample(r.t, r.n, 1, r.boot_id, r.data)] * 2)
    assert kept > 500


# --- the averages ---------------------------------------------------------


def test_an_average_weights_by_samples_and_keeps_the_maximum() -> None:
    got = average([sample(0, 6, v={"a": [10, 20]}), sample(1, 2, v={"a": [50, 90]})])
    assert got == {"v": {"a": [20.0, 90.0]}}


def test_totals_add_up_and_last_values_become_a_pair() -> None:
    got = average(
        [
            sample(0, net={"errors_total": 3}, fs={"/": {"used_pct": 70}}),
            sample(1, net={"errors_total": 4}, fs={"/": {"used_pct": 80}}),
        ]
    )
    assert got == {"net": {"errors_total": 7.0}, "fs": {"/": {"used_pct": [75.0, 80.0]}}}


def test_a_reading_missing_from_some_rows_is_averaged_over_the_others() -> None:
    got = average(
        [sample(0, v={"a": [1, 1]}), sample(1, v={"b": [9, 9]}), sample(2, v={"a": [3, 5]})]
    )
    assert got == {"v": {"a": [2.0, 5.0], "b": [9.0, 9.0]}}


def test_lists_are_joined_flags_take_the_last_and_blocked_names_their_peak() -> None:
    got = average(
        [
            sample(0, failed_units=["b"], reboot_needed=False, blocked_names={"find": 9, "ls": 1}),
            sample(1, failed_units=["a", "b"], reboot_needed=True, blocked_names={"find": 2}),
        ]
    )
    assert got == {
        "failed_units": ["a", "b"],
        "reboot_needed": True,
        "blocked_names": {"find": 9.0, "ls": 1.0},
    }


def test_only_the_ten_most_blocked_names_are_kept() -> None:
    names = {f"p{i:02}": i for i in range(15)}
    got = average([sample(0, blocked_names=names)])["blocked_names"]
    assert got == {f"p{i:02}": float(i) for i in range(14, 4, -1)}


def test_a_name_that_is_a_reading_in_one_row_and_a_group_in_another_does_no_harm() -> None:
    got = average([sample(0, v={"a": 1}), sample(1, v={"a": {"b": 2}})])
    assert got["v"] in ({"a": [1.0, 1.0]}, {"a": {"b": [2.0, 2.0]}})


def test_averaging_the_averages_gives_the_average_of_the_minutes() -> None:
    rng = random.Random(10)
    rows = [sample(i, rng.randrange(1, 7), v={"a": [rng.random() * 9, 9]}) for i in range(30)]
    halves = [rows[i : i + 10] for i in (0, 10, 20)]
    tens = [Sample(h[0].t, sum(s.n for s in h), 10, "a", average(h)) for h in halves]
    (direct,) = points(rows, MINUTE, 30 * ONE, 1)
    (stepped,) = points(tens, MINUTE, 30 * ONE, 1)
    assert stepped.mean[0] == pytest.approx(direct.mean[0])
    assert stepped.peak == direct.peak


def test_buckets_start_on_the_ten_minutes() -> None:
    for minute, start in ((0, 0), (9, 0), (10, 10), (59, 50)):
        assert bucket_of(MINUTE + minute * ONE) == MINUTE + start * ONE


# --- the plots ------------------------------------------------------------


def test_points_leave_gaps_where_there_are_no_rows() -> None:
    rows = [sample(0, v={"a": [1, 2]}), sample(1, v={"a": [3, 8]}), sample(6, v={"a": [5, 5]})]
    (got,) = points(rows, MINUTE, 2 * ONE, 4)
    assert got.path == ("v", "a")
    assert got.mean == [2.0, None, None, 5.0]
    assert got.peak == [8.0, None, None, 5.0]


def test_a_total_is_plotted_as_an_amount_per_minute_at_either_resolution() -> None:
    minutes = [sample(i, net={"e_total": 6}) for i in range(10)]
    ten = [Sample(MINUTE, 60, 10, "a", average(minutes))]
    for rows in (minutes, ten):
        (got,) = points(rows, MINUTE, 10 * ONE, 1)
        assert (got.mean, got.peak) == ([6.0], [None])


def test_rows_outside_the_points_and_readings_that_are_not_numbers_are_left_out() -> None:
    rows = [sample(-1, v={"a": 1}), sample(0, note="x", up=True, l=["u"]), sample(2, v={"a": 1})]
    assert points(rows, MINUTE, ONE, 2) == []


def test_an_average_and_a_plot_hold_a_limited_number_of_readings() -> None:
    """Rows may each bring new names, and the readings in the most rows are the ones to keep."""
    new = [{f"r{m}_{i}": 1 for i in range(400)} for m in range(4)]
    rows = [sample(m, v={**names, "steady": 5}) for m, names in enumerate(new)]
    kept = average(rows)["v"]
    assert isinstance(kept, dict)
    assert (len(kept), kept["steady"]) == (message.MAX_READINGS, [5, 5])
    assert len(points(rows, MINUTE, ONE, 4)) == averages.MAX_SERIES


def test_a_reading_already_plotted_goes_on_past_the_limit() -> None:
    full = {f"r{i}": 1 for i in range(averages.MAX_SERIES)}
    got = points([sample(0, v=full), sample(1, v={"new": 1, "r7": 2})], MINUTE, ONE, 2)
    assert len(got) == averages.MAX_SERIES
    assert next(s for s in got if s.path == ("v", "r7")).mean == [1.0, 2.0]


def test_a_large_total_stays_within_what_a_plot_accepts() -> None:
    for sign in (1, -1):
        got = average([sample(m, net={"x_total": sign * 4e17}) for m in range(10)])
        assert got == {"net": {"x_total": sign * message.MAX_NUMBER}}


def test_averages_keep_nine_digits() -> None:
    assert average([sample(0, v={"a": 123456789.4})]) == {"v": {"a": [123456789, 123456789]}}


def test_a_joined_list_has_a_limit() -> None:
    rows = [sample(m, units=[f"u{m}{i}" for i in range(9)]) for m in range(3)]
    joined = average(rows)["units"]
    assert joined == sorted(u for r in rows for u in r.data["units"])[: message.MAX_LIST]  # type: ignore[attr-defined]  # a list here


def test_a_row_left_out_of_a_plot_does_not_end_it() -> None:
    (got,) = points([sample(-1, v={"a": 1}), sample(1, v={"a": 5})], MINUTE, ONE, 2)
    assert got.mean == [None, 5.0]
    peaks = blocked_peaks([sample(0), sample(1, blocked_names={"ls": 2})])
    assert peaks == [("ls", 2.0, MINUTE + ONE)]


def test_a_row_held_for_its_blocked_processes_holds_nothing_else() -> None:
    names = {f"p{i:02}": i for i in range(12)}
    slim = averages.without_readings(sample(3, boot="b", v={"a": 1}, blocked_names=names))
    kept = {f"p{i:02}": i for i in range(11, 1, -1)}
    assert slim == sample(3, boot="b", blocked_names=kept)


def test_a_blocked_process_keeps_the_first_time_it_reached_its_peak() -> None:
    rows = [sample(m, blocked_names={"ls": 2}) for m in range(3)]
    assert blocked_peaks(rows) == [("ls", 2.0, MINUTE)]


def test_blocked_processes_are_ranked_by_their_peak() -> None:
    rows = [sample(0, blocked_names={"ls": 1, "find": 3}), sample(1, blocked_names={"ls": 7})]
    assert blocked_peaks([*rows, sample(2)]) == [("ls", 7.0, MINUTE + ONE), ("find", 3.0, MINUTE)]


def test_a_restart_is_where_the_boot_id_changes() -> None:
    rows = [sample(0, boot=None), sample(1), sample(2, boot=None), sample(3), sample(4, boot="b")]
    assert boots(rows) == [MINUTE + 4 * ONE]


# --- the verdicts ---------------------------------------------------------

LONG_AGO = NOW - timedelta(days=1)


def contact(age: timedelta) -> Contact:
    return Contact(NOW - age, 0.0, "1.0")


def verdict(
    disks: dict[str, Any] | None = None,
    silent: timedelta = ONE,
    behind: timedelta = ONE,
    since: datetime = LONG_AGO,
) -> health.Verdict:
    data = {"filesystems": disks or {"/": {"used_pct": 1}}}
    return judge(contact(silent), (NOW - behind, data), NOW, since)


@pytest.mark.parametrize(
    ("used", "state"),
    [(0, "pass"), (89.9, "pass"), (90, "warn"), (94.9, "warn"), (95, "fail"), (100, "fail")],
)
def test_the_disk_limits(used: float, state: str) -> None:
    for name in ("used_pct", "inodes_pct"):
        for reading in (used, [0, used]):
            assert verdict({"/": {name: 1}, "/data": {name: reading}}).state == state


def test_silence_is_a_failure_after_ten_minutes() -> None:
    assert verdict(silent=timedelta(minutes=9, seconds=59)).state == "pass"
    got = verdict(silent=timedelta(minutes=10))
    assert (got.state, got.reason) == ("fail", "silent")


def test_silence_while_sentinel_was_down_is_no_verdict() -> None:
    got = verdict(silent=timedelta(hours=3), since=NOW - timedelta(minutes=9))
    assert is_inconclusive(got.state, {"reason": got.reason})
    assert verdict(silent=timedelta(hours=3), since=NOW - timedelta(minutes=10)).state == "fail"


def test_a_server_catching_up_is_no_verdict() -> None:
    got = verdict({"/": {"used_pct": 99}}, behind=timedelta(minutes=10))
    assert is_inconclusive(got.state, {"reason": got.reason})
    assert judge(contact(ONE), None, NOW, LONG_AGO).state == "skip"


def test_a_server_that_never_reported_closes_no_question() -> None:
    got = judge(None, None, NOW, LONG_AGO)
    assert (got.state, got.reason) == ("skip", "never_reported")


def test_odd_readings_are_no_reason_to_fail() -> None:
    odd = {"/": 5, "/a": {"used_pct": "99"}, "/b": {}, "/c": {"used_pct": True}}
    assert verdict(odd).state == "pass"


@pytest.mark.parametrize(
    "data", [{}, {"filesystems": "x"}, {"filesystems": {}}, {"values": {"load1": 1}}]
)
def test_a_row_without_its_disks_is_a_warning(data: dict[str, Any]) -> None:
    """A pass would close the alarm of a disk that has become unreadable."""
    got = judge(contact(ONE), (NOW, data), NOW, LONG_AGO)
    assert (got.state, got.summary) == ("warn", "its disks can't be read")


@pytest.mark.parametrize(("minutes", "state"), [(9, "skip"), (10, "warn"), (75, "warn")])
def test_a_server_whose_rows_are_all_refused_is_a_warning(minutes: int, state: str) -> None:
    told = Contact(NOW - ONE, 0.0, "1.0", NOW - minutes * ONE)
    before = (NOW - timedelta(hours=2), {"filesystems": {"/": {"used_pct": 9}}})
    for newest in (None, before):
        got = judge(told, newest, NOW, LONG_AGO)
        assert got.state == state
        if state == "warn":
            assert got.summary == "its readings can't be stored"
            assert got.detail == f"for {minutes} min"


@pytest.mark.parametrize(
    ("offset", "state"), [(120.0, "skip"), (121.0, "warn"), (-120.0, "skip"), (-121.0, "warn")]
)
def test_a_wrong_clock_is_a_warning(offset: float, state: str) -> None:
    """All the rows of a fast clock are refused as early, which must not look like silence."""
    told = Contact(NOW - ONE, offset, "1.0")
    got = judge(told, None, NOW, LONG_AGO)
    assert got.state == state
    if state == "warn":
        side = "ahead" if offset > 0 else "behind"
        assert (got.summary, got.detail) == ("its clock is wrong", f"2 min {side}")
        full = (NOW, {"filesystems": {"/": {"used_pct": 99}}})
        assert judge(told, full, NOW, LONG_AGO).summary == "a disk is almost full"
        roomy = (NOW, {"filesystems": {"/": {"used_pct": 9}}})
        assert judge(told, roomy, NOW, LONG_AGO).summary == "its clock is wrong"


def test_the_words_for_each_state() -> None:
    full, filling = {"/": {"used_pct": 95}}, {"/": {"used_pct": 90}}
    silent = verdict(silent=timedelta(minutes=12, seconds=40))
    assert (silent.summary, silent.detail) == ("not reporting", "last message 12 min ago")
    waiting = verdict(silent=timedelta(hours=1), since=NOW)
    assert waiting.summary == "waiting for a new report"
    assert judge(None, None, NOW, LONG_AGO).summary == "has not reported yet"
    assert verdict(full).summary == "a disk is almost full"
    assert verdict(filling).summary == "a disk is filling up"
    assert verdict().summary == "reporting, no problems found"


def test_the_general_message_names_nothing() -> None:
    got = verdict({"/secret-mount": {"used_pct": 97.2}})
    assert got.detail == "/secret-mount used 97.2%"
    assert "secret" not in got.summary
    assert not any(c.isdigit() for c in got.summary)


# --- the settings of a deployment with servers ----------------------------

SETTINGS_PROBE = """
import asyncio, logging
from types import SimpleNamespace
logging.basicConfig(format="%(message)s")
import backend.checks
from backend import config, digest, retention
from backend.registry import CHECKS
async def armed():
    task = retention.RetentionTask(None, SimpleNamespace(
        db_retention_days=None, archive_retention_days=None, retention_hour_utc=9))
    await task.start()
    started = task._task is not None
    await task.stop()
    return started
ids = sorted(i for i in CHECKS if i.startswith("servers."))
print(ids, sorted(i for i in config.RECORD_ONLY_TRIAL_CHECKS if i.startswith("servers.")),
      all(i.startswith(digest._UNREPORTED_PREFIXES) for i in ids), asyncio.run(armed()))
"""


def test_servers_are_on_trial_out_of_the_report_and_cleaned_up_after() -> None:
    entries = f"4:hidden-alpha:{digest('a')},oops-secret,12:hidden-beta:{digest('b')}"
    env = {**os.environ, "SENTINEL_VITALS_SERVERS": entries, "PYTHONPATH": str(ROOT)}
    done = subprocess.run(
        [sys.executable, "-c", SETTINGS_PROBE],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    ids = ["servers.vitals.12", "servers.vitals.4"]
    assert done.stdout.strip() == f"{ids} {ids} True True", done.stderr[-2000:]
    assert "SENTINEL_VITALS_SERVERS: entry 2" in done.stderr
    assert not any(s in done.stdout + done.stderr for s in ("hidden", "secret"))


# --- the rate -------------------------------------------------------------


def test_the_message_rate_is_kept_per_server() -> None:
    clock = [100.0]
    rate = MessageRate(12, 60.0, lambda: clock[0])
    assert [rate.take(1) for _ in range(12)] == [0.0] * 12
    clock[0] = 110.0
    assert rate.take(1) == 50.0
    assert rate.take(2) == 0.0
    clock[0] = 160.0
    assert rate.take(1) == 0.0


# --- the public check -----------------------------------------------------


class FakePool:
    """A pool whose one query returns a fixed row."""

    def __init__(self, found: dict[str, Any]) -> None:
        self.found = found

    def acquire(self, timeout: float) -> FakePool:
        assert timeout > 0
        return self

    async def __aenter__(self) -> FakePool:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def fetch(self, _query: str, numbers: list[int]) -> list[dict[str, Any]]:
        assert numbers == [4]
        return [self.found]


def test_the_public_check_says_nothing_but_the_number_and_a_general_message() -> None:
    now = datetime.now(UTC)
    found = {
        "server_no": 4,
        "received_at": now,
        "clock_offset_s": 0.2,
        "script": "1.0",
        "refused_since": None,
        "t": now,
        "n": 6,
        "boot_id": "boot-secret",
        "readings": {
            "filesystems": {"/secret-mount": {"used_pct": 97.0}},
            "blocked_names": {"secret-job": 4},
            "failed_units": ["secret.service"],
        },
        "first_t": now,
    }
    check = ServerVitalsCheck(Server(4, "secret-name", digest("secret-token")))
    result = asyncio.run(check.run(SimpleNamespace(pool=FakePool(found))))  # type: ignore[arg-type]  # only the pool is used
    assert (result.check_id, result.target, result.stage) == ("servers.vitals.4", "Server 4", "SRV")
    assert (result.status, result.summary) == ("fail", "a disk is almost full")
    assert result.payload == {"reason": "disk"}
    assert result.metrics == {}
    assert "secret" not in repr(result)


def test_the_limits_agree_with_the_message_format() -> None:
    assert (message.MAX_ROWS, message.MAX_MESSAGE_BYTES) == (60, 262_144)
    assert (message.MAX_ROW_AGE.days, message.MAX_ROW_LEAD) == (8, 2 * ONE)
    assert averages.BUCKET == 10 * ONE
