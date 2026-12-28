"""Radome's /status contract: the parser, its agreement with the schema, and the checks.

Run directly (no DB, no network):

    python validation_tests/test_radome_status.py

The schema and the four examples in fixtures/radome_status/ are copies of the
contract in Radome's repo (wiki plans/118-). Set RADOME_CONTRACT to that
repo's contract/ folder and the test also checks the copies are current.

Sentinel's parser is strict on the fields it reads and lenient on the rest,
while the schema refuses any unknown field. The two must agree on every
known field, so the mutation table below runs each broken document through
both and fails on any case where one refuses and the other accepts. The
cases where Sentinel is stricter on purpose (values Python's json lets
through but JSON has no way to write) are listed apart.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import gzip
import json
import logging
import os
import socket
import ssl
import time
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpcore
import httpx
from jsonschema import Draft202012Validator
from typing_extensions import override

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "validation_tests" / "fixtures" / "radome_status"
TOKEN = "test-token_value.1"
sys.path.insert(0, str(ROOT))
os.environ["SENTINEL_PROFILE"] = "xqpi"
os.environ.pop("SENTINEL_BACKEND_ROOT", None)
os.environ["SENTINEL_RADOME_URL"] = "https://radome.example.test/"
os.environ["SENTINEL_RADOME_TOKEN"] = TOKEN
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: E402,F401  registers the checks once the env is set
from backend import radome_status as rs  # noqa: E402  after the env is set
from backend.alarms.suppression import is_inconclusive  # noqa: E402  after the env is set
from backend.check_labels import pretty_check_label  # noqa: E402  after the env is set
from backend.checks import layer0_radome as l0r  # noqa: E402  after the env is set
from backend.checks.base import Check, CheckResult  # noqa: E402  after the env is set
from backend.checks.transports.http import BoundedResponse  # noqa: E402  after the env is set
from backend.registry import CHECKS  # noqa: E402  after the env is set
from backend.alarms.suppression import build_depends_on_index  # noqa: E402  after the env is set
from backend.scheduler import (  # noqa: E402  after the env is set
    Scheduler,
    _find_unhealthy_ancestor,
    _summary_looks_like_dns,
)

failures: list[str] = []
RUN_TIMEOUT_S = 10.0


def check(label: str, cond: bool, detail: str = "") -> None:
    """Print one assertion and record a failure."""
    print(f"  {'ok  ' if cond else 'FAIL'}  {label}" + (f"  — {detail}" if detail else ""))
    if not cond:
        failures.append(label)


def example(name: str) -> dict[str, Any]:
    """One example document, parsed as JSON."""
    doc: dict[str, Any] = json.loads((CONTRACT / "examples" / f"status-{name}.json").read_text())
    return doc


def validator() -> Draft202012Validator:
    """The contract's schema, with the format checker on."""
    schema = json.loads((CONTRACT / "status.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


SCHEMA = validator()
EXAMPLES = ("all-pass", "storage-failed", "component-stale", "fresh-start")


def verdicts(doc: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Parse a document and judge each expected component."""
    parsed = rs.parse_document(doc)
    return {n: rs.judge_component(parsed, parsed.components[n]) for n in rs.EXPECTED_COMPONENTS}


def raises(fn: Callable[[], object], kind: type[BaseException]) -> str | None:
    """Run fn and return the message of the `kind` it raised, or None if it raised nothing."""
    try:
        fn()
    except kind as e:
        return str(e)
    return None


def test_examples() -> None:
    """The four examples pass the schema and give the verdicts plan 118 describes."""
    print("the examples, through the schema and the parser:")
    for name in EXAMPLES:
        errors = [e.message for e in SCHEMA.iter_errors(example(name))]
        check(f"{name} passes the schema", not errors, "; ".join(errors[:2]))
    check(
        "the format checker is live (month 13 is refused, not only pattern-matched)",
        not SCHEMA.is_valid({**example("all-pass"), "generated_at": "2026-13-15T20:01:02Z"}),
    )
    got = verdicts(example("all-pass"))
    check("all-pass: eight passes", {v for v, _ in got.values()} == {"pass"}, str(got))
    got = verdicts(example("storage-failed"))
    check("storage-failed: storage fails", got["storage"][0] == "fail", str(got["storage"]))
    check(
        "storage-failed: the summary says since when",
        got["storage"][1].endswith("(since 2026-12-15 18:02Z)"),
        got["storage"][1],
    )
    check("storage-failed: catalog warns", got["catalog"][0] == "warn", str(got["catalog"]))
    check(
        "storage-failed: the other six pass",
        all(got[n][0] == "pass" for n in ("db", "mail", "backups", "disk", "logins", "downloads")),
    )
    got = verdicts(example("component-stale"))
    check("component-stale: disk fails as stale", got["disk"][0] == "fail", str(got["disk"]))
    check("component-stale: the summary says stale", got["disk"][1].startswith("stale: says pass"))
    check(
        "component-stale: only disk fails",
        [n for n, (v, _) in got.items() if v != "pass"] == ["disk"],
    )
    parsed = rs.parse_document(example("component-stale"))
    age = rs.measured_age_s(parsed, parsed.components["disk"])
    check("component-stale: disk's age is 2,722 s", age == 2722.0, str(age))
    got = verdicts(example("fresh-start"))
    check("fresh-start: unknown warns and never passes", {v for v, _ in got.values()} == {"warn"})
    check("fresh-start: the summary says unknown", got["db"][1].startswith("unknown: "))


def with_extras(doc: dict[str, Any]) -> dict[str, Any]:
    """A copy of `doc` with an unknown field at the top, in a component, and an extra component."""
    out = copy.deepcopy(doc)
    out["region"] = "west"
    out["components"]["db"]["replicas"] = 2
    extra = copy.deepcopy(out["components"]["mail"])
    extra["state"] = "fail"
    out["components"]["queue"] = extra
    return out


def test_leniency() -> None:
    """Unknown fields and components change no verdict, which the schema can't allow."""
    print("\nunknown fields and components are recorded and change no verdict:")
    for name in EXAMPLES:
        doc = with_extras(example(name))
        check(f"{name}: the strict schema refuses the additions", not SCHEMA.is_valid(doc))
        check(
            f"{name}: the parser gives the same verdicts", verdicts(doc) == verdicts(example(name))
        )
    parsed = rs.parse_document(with_extras(example("all-pass")))
    check("the top-level field is named", parsed.unknown_fields == ("region",))
    check("the component field is named", parsed.components["db"].unknown_fields == ("replicas",))
    check("the extra component is kept", parsed.extra_components() == ("queue",))
    check(
        "a failing extra component counts nowhere", "queue" not in l0r.status_summary(parsed)[:40]
    )
    broken = with_extras(example("all-pass"))
    broken["components"]["queue"]["interval_s"] = 0
    broken["components"]["Bad-Name"] = {}
    parsed = rs.parse_document(broken)
    check(
        "a broken extra component is reported on its own",
        set(parsed.broken_extras) == {"queue", "'Bad-Name'"},
        str(parsed.broken_extras),
    )
    check(
        "and the eight are still judged",
        set(parsed.components) >= set(rs.EXPECTED_COMPONENTS),
    )
    named = example("all-pass")
    for name in ("q" * 32, "q" * 33):
        named["components"][name] = copy.deepcopy(named["components"]["mail"])
    parsed = rs.parse_document(named)
    check("a 32-character component name is kept", "q" * 32 in parsed.components)
    check(
        "a 33-character one is reported as broken",
        "q" * 33 not in parsed.components and f"'{'q' * 33}'" in parsed.broken_extras,
    )


def mutate(path: tuple[str, ...], value: object) -> dict[str, Any]:
    """A copy of all-pass with the field at `path` set to `value`, or removed for DELETE."""
    doc = example("all-pass")
    node: Any = doc
    for key in path[:-1]:
        node = node[key]
    if value is DELETE:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return doc


DELETE = object()
DB = ("components", "db")
# Each case breaks one known field. The schema and the parser must both refuse it.
BROKEN: list[tuple[str, tuple[str, ...], object]] = [
    *[
        (f"no {f}", (f,), DELETE)
        for f in ("schema", "service", "git_sha", "generated_at", "started_at", "components")
    ],
    ("schema as a string", ("schema",), "1"),
    ("schema as true", ("schema",), True),
    ("schema 1.5", ("schema",), 1.5),
    ("service misnamed", ("service",), "sentinel"),
    ("git_sha in capitals", ("git_sha",), "1A2B3C4"),
    ("git_sha too short", ("git_sha",), "1a2b3c"),
    ("git_sha too long", ("git_sha",), "a" * 41),
    ("git_sha with a final newline", ("git_sha",), "1a2b3c4\n"),
    ("git_sha in Arabic-Indic digits", ("git_sha",), "١٢٣٤٥٦٧"),
    ("generated_at month 13", ("generated_at",), "2026-13-15T20:01:02Z"),
    ("generated_at Feb 30", ("generated_at",), "2026-02-30T00:00:00Z"),
    ("generated_at hour 24", ("generated_at",), "2026-12-15T24:00:00Z"),
    ("generated_at leap second", ("generated_at",), "2026-12-15T23:59:60Z"),
    ("generated_at with a space", ("generated_at",), "2026-12-15 20:01:02Z"),
    ("generated_at with an offset", ("generated_at",), "2026-12-15T20:01:02+00:00"),
    ("generated_at with a final newline", ("generated_at",), "2026-12-15T20:01:02Z\n"),
    ("generated_at with 7 fraction digits", ("generated_at",), "2026-12-15T20:01:02.1234567Z"),
    ("started_at as a number", ("started_at",), 1765828800),
    ("components as a list", ("components",), []),
    *[(f"no {n}", ("components", n), DELETE) for n in rs.EXPECTED_COMPONENTS],
    ("db as a list", DB, []),
    *[
        (f"db without {f}", (*DB, f), DELETE)
        for f in ("state", "message", "checked_at", "since", "interval_s", "metrics")
    ],
    ("state ok", (*DB, "state"), "ok"),
    ("state PASS", (*DB, "state"), "PASS"),
    ("state with a final newline", (*DB, "state"), "pass\n"),
    ("empty message", (*DB, "message"), ""),
    ("message of 201 characters", (*DB, "message"), "a" * 201),
    ("message of two lines", (*DB, "message"), "a\nb"),
    ("message with a carriage return", (*DB, "message"), "a\rb"),
    ("message with a final newline", (*DB, "message"), "a\n"),
    ("message as a number", (*DB, "message"), 5),
    ("checked_at with an offset", (*DB, "checked_at"), "2026-12-15T20:00:31+01:00"),
    ("since as null", (*DB, "since"), None),
    ("interval_s 0", (*DB, "interval_s"), 0),
    ("interval_s -60", (*DB, "interval_s"), -60),
    ("interval_s 1.5", (*DB, "interval_s"), 1.5),
    ("interval_s as a string", (*DB, "interval_s"), "60"),
    ("interval_s as true", (*DB, "interval_s"), True),
    ("interval_s past a day", (*DB, "interval_s"), 86_401),
    ("a metric past 2^53 - 1", (*DB, "metrics"), {"query_ms": 2**53}),
    ("a metric below -(2^53 - 1)", (*DB, "metrics"), {"query_ms": -(2**53)}),
    ("an inf metric", (*DB, "metrics"), {"query_ms": float("inf")}),
    ("a 10**400 metric", (*DB, "metrics"), {"query_ms": 10**400}),
    ("the reserved metric name", (*DB, "metrics"), {"measured_age_s": 1}),
    ("metrics as a list", (*DB, "metrics"), []),
    ("metric in capitals", (*DB, "metrics"), {"Query_ms": 1}),
    ("metric name with a final newline", (*DB, "metrics"), {"query_ms\n": 1}),
    ("metric as a string", (*DB, "metrics"), {"query_ms": "2.1"}),
    ("metric as true", (*DB, "metrics"), {"query_ms": True}),
    ("metric as null", (*DB, "metrics"), {"query_ms": None}),
    ("17 metrics", (*DB, "metrics"), {f"m{i}": i for i in range(17)}),
]
# Integral floats are integers to JSON Schema, so both accept them.
ACCEPTED: list[tuple[str, tuple[str, ...], object]] = [
    ("schema 1.0", ("schema",), 1.0),
    ("interval_s 60.0", (*DB, "interval_s"), 60.0),
    ("6 fraction digits", ("generated_at",), "2026-12-15T20:01:02.123456Z"),
    ("16 metrics", (*DB, "metrics"), {f"m{i}": i for i in range(16)}),
    ("message of 200 characters", (*DB, "message"), "a" * 200),
    ("empty metrics", (*DB, "metrics"), {}),
    ("interval_s of a day", (*DB, "interval_s"), 86_400),
    ("a metric at 2^53 - 1", (*DB, "metrics"), {"query_ms": 2**53 - 1}),
    ("a metric at -(2^53 - 1)", (*DB, "metrics"), {"query_ms": -(2**53 - 1)}),
]


def test_agreement() -> None:
    """The parser refuses what the schema refuses on known fields, and accepts what it accepts."""
    print("\nthe parser and the schema agree on every known field:")
    disagree: list[str] = []
    for label, path, value in BROKEN:
        doc = mutate(path, value)
        schema_ok = SCHEMA.is_valid(doc)
        parser_error = raises(partial(rs.parse_document, doc), rs.StatusError)
        if schema_ok or parser_error is None:
            disagree.append(
                f"{label} (schema {'accepts' if schema_ok else 'refuses'},"
                f" parser {'accepts' if parser_error is None else 'refuses'})"
            )
    check(
        f"all {len(BROKEN)} broken documents are refused by both",
        not disagree,
        "; ".join(disagree[:4]),
    )
    for label, path, value in ACCEPTED:
        doc = mutate(path, value)
        error = raises(partial(rs.parse_document, doc), rs.StatusError)
        check(f"both accept {label}", SCHEMA.is_valid(doc) and error is None, error or "")
    error = raises(lambda: rs.parse_document(mutate(("schema",), 2)), rs.SchemaMajorError)
    check(
        "schema 2 is its own error, naming the major",
        error is not None and "schema 2" in error,
        error or "",
    )
    error = raises(lambda: rs.parse_document(mutate((*DB, "interval_s"), "60")), rs.StatusError)
    check(
        "an error names the field",
        error is not None and "components.db.interval_s" in error,
        error or "",
    )
    error = raises(
        lambda: rs.parse_document(mutate(("components", "mail"), DELETE)), rs.StatusError
    )
    check(
        "a missing component is named", error is not None and "missing mail" in error, error or ""
    )
    error = raises(lambda: rs.parse_document(mutate(("git_sha",), "x" * 5000)), rs.StatusError)
    check(
        "a long bad value is cut short in the error",
        error is not None and len(error) < 200,
        str(len(error or "")),
    )


def test_stricter_than_schema() -> None:
    """Values Python's json lets through, which the schema accepts and the parser refuses."""
    print("\nwhere Sentinel is stricter than the schema, on purpose:")
    # NaN passes any minimum and maximum, since every comparison with it is false.
    doc = mutate((*DB, "metrics"), {"query_ms": float("nan")})
    check("the schema accepts a NaN metric", SCHEMA.is_valid(doc))
    check(
        "the parser refuses it",
        raises(partial(rs.parse_document, doc), rs.StatusError) is not None,
    )
    body = json.dumps(example("all-pass")).encode()
    bad_bodies = {
        "a NaN token": body.replace(b'"query_ms": 2.1', b'"query_ms": NaN'),
        "an Infinity token": body.replace(b'"query_ms": 2.1', b'"query_ms": Infinity'),
        "-Infinity": body.replace(b'"query_ms": 2.1', b'"query_ms": -Infinity'),
        "1e400, which json reads as inf": body.replace(b'"query_ms": 2.1', b'"query_ms": 1e400'),
        "a repeated top-level key": body.replace(b'"schema": 1', b'"schema": 1, "schema": 1'),
        "a repeated key in a component": body.replace(
            b'"query_ms": 2.1', b'"query_ms": 2.1, "query_ms": 2.1'
        ),
        "a 5,000-digit integer": body.replace(b'"query_ms": 2.1', b'"query_ms": ' + b"9" * 5000),
        "Latin-1 bytes": body.replace(b'"Postgres', b'"Postgr\xe9s'),
        "a byte-order mark": b"\xef\xbb\xbf" + body,
        "deep nesting": b"[" * 200_000 + b"]" * 200_000,
        "not JSON": b"<html>502 Bad Gateway</html>",
        # Valid JSON padded with whitespace, so only the size limit refuses it.
        "an oversize body": body + b" " * (rs.MAX_DOCUMENT_BYTES + 1 - len(body)),
    }
    check(
        "the unbroken body decodes",
        raises(lambda: rs.decode_document(body), rs.StatusError) is None,
    )
    for label, bad in bad_bodies.items():
        check(
            f"decode refuses {label}",
            raises(partial(rs.decode_document, bad), rs.StatusError) is not None,
        )
    at_limit = body + b" " * (rs.MAX_DOCUMENT_BYTES - len(body))
    check(
        "a body at exactly the limit decodes",
        raises(lambda: rs.decode_document(at_limit), rs.StatusError) is None,
    )
    error = raises(lambda: rs.decode_document(bad_bodies["an oversize body"]), rs.StatusError)
    check("the oversize error names the limit", "65536 byte limit" in (error or ""), error or "")
    # Under the size cap, so the parser's own depth limit is what refuses it.
    nested = b"[" * 30_000 + b"]" * 30_000
    error = raises(partial(rs.decode_document, nested), rs.StatusError)
    check(
        "nesting under the size cap is refused for its depth",
        "nests too deeply" in (error or ""),
        error or "",
    )


def test_storable_text() -> None:
    """Text the checks store holds no NUL and no lone surrogate."""
    print("\ntext that Postgres can store:")
    # Postgres text can't hold NUL, and a lone surrogate can't be encoded as UTF-8.
    for label, message in (
        ("NUL", "a\x00b"),
        ("a tab", "a\tb"),
        ("DEL", "a\x7fb"),
        ("a high surrogate", "a\ud800b"),
        ("a low surrogate", "a\udc80b"),
    ):
        doc = mutate((*DB, "message"), message)
        check(
            f"both the schema and the parser refuse a message with {label}",
            not SCHEMA.is_valid(doc)
            and raises(partial(rs.parse_document, doc), rs.StatusError) is not None,
        )
    # str(OSError) quotes a file name with repr, so its surrogate arrives as six characters.
    doc = mutate((*DB, "message"), "can't open /share/\\udcff.nc")
    check(
        "a repr-quoted surrogate in OS error text is accepted by both",
        SCHEMA.is_valid(doc) and raises(partial(rs.parse_document, doc), rs.StatusError) is None,
    )
    doc = example("all-pass")
    doc["\x00bad\udc80"] = 1
    doc["components"]["db"]["\x00also"] = 1
    parsed = rs.parse_document(doc)
    recorded = json.dumps([parsed.unknown_fields, parsed.components["db"].unknown_fields])
    check(
        "unknown names are recorded as ASCII escapes, storable in Postgres",
        "\\u0000" not in recorded and recorded.isascii() and "\\\\x00bad\\\\udc80" in recorded,
        recorded,
    )


def test_rules() -> None:
    """The stale boundary, the state map, and the replay rule."""
    print("\nthe rules:")
    doc = rs.parse_document(example("all-pass"))
    db = doc.components["db"]
    limit = rs.STALE_FACTOR * db.interval_s
    past = dataclasses.replace(db, checked_at=doc.generated_at - timedelta(seconds=limit + 1))

    def measured(seconds_before: float) -> rs.Component:
        return dataclasses.replace(
            db, checked_at=doc.generated_at - timedelta(seconds=seconds_before)
        )

    # Literal ages, so a changed factor fails here: plan 118 sets 3 for a 60 s interval.
    check("179 s old is not stale", rs.judge_component(doc, measured(179))[0] == "pass")
    check("180 s old is not stale", rs.judge_component(doc, measured(180))[0] == "pass")
    check("181 s old is stale", rs.judge_component(doc, measured(181))[0] == "fail")
    check(
        "100 s old in a document 79 s old on arrival is not stale",
        rs.judge_component(doc, measured(100), lag_s=79)[0] == "pass",
    )
    check(
        "100 s old in a document 81 s old on arrival is stale",
        rs.judge_component(doc, measured(100), lag_s=81)[0] == "fail",
    )
    check(
        "measured 1 s after the document (rounding) passes",
        rs.judge_component(doc, measured(-1))[0] == "pass",
    )
    verdict, summary = rs.judge_component(doc, measured(-2))
    check(
        "measured 2 s after the document fails as misdated",
        verdict == "fail" and summary.startswith("misdated"),
        summary,
    )
    check("ten years after fails too", rs.judge_component(doc, measured(-315_360_000))[0] == "fail")
    for bad in (-1.0, float("nan")):
        check(
            f"lag_s {bad} is refused",
            raises(partial(rs.judge_component, doc, db, lag_s=bad), ValueError) is not None,
        )
    stale_fail = dataclasses.replace(past, state="fail")
    check(
        "stale beats a reported fail too",
        rs.judge_component(doc, stale_fail)[1].startswith("stale: says fail"),
    )
    check("the state map never passes unknown", rs.STATE_VERDICT["unknown"] == "warn")
    later = dataclasses.replace(doc, generated_at=doc.generated_at + timedelta(seconds=1))
    check("the first document isn't a replay", not rs.is_replay([], doc))
    check("a newer document isn't", not rs.is_replay([doc.generated_at], later))
    check(
        "a new stamp older than the last isn't either, since Radome's clock may step back",
        not rs.is_replay([later.generated_at], doc),
    )
    check("the same stamp is a replay", rs.is_replay([doc.generated_at], doc))
    check(
        "a stamp seen two documents ago is a replay too (a cache alternating A, B, A)",
        rs.is_replay([doc.generated_at, later.generated_at], doc),
    )
    test_document_time(doc)


def test_document_time(doc: rs.StatusDocument) -> None:
    """generated_at against Sentinel's clock, at literal bounds of 5 min."""
    for lag, want in (
        (299, None),
        (300, None),
        (301, "fail"),
        (-299, None),
        (-300, None),
        (-301, "warn"),
    ):
        got = rs.judge_document_time(doc, doc.generated_at + timedelta(seconds=lag))
        check(
            f"a document {lag} s behind Sentinel's clock: {want}",
            (got[0] if got else None) == want,
            str(got),
        )
    check(
        "a naive clock is refused",
        raises(partial(rs.judge_document_time, doc, datetime(2026, 12, 15)), ValueError)  # noqa: DTZ001  the naive time is the case under test
        is not None,
    )


HANG = object()


class FakeHttp:
    """Answers each URL from a table, and records every call.

    An answer is a response, an exception to raise, or HANG to never answer.
    """

    def __init__(self) -> None:
        self.answers: dict[str, object] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get_bounded(self, url: str, max_bytes: int, **kw: Any) -> BoundedResponse:
        self.calls.append((url, {**kw, "max_bytes": max_bytes}))
        answer = self.answers[url]
        if answer is HANG:
            await asyncio.sleep(3600)
        if isinstance(answer, BaseException):
            raise answer
        assert isinstance(answer, httpx.Response)
        body = answer.content
        return BoundedResponse(answer, body[:max_bytes], over_limit=len(body) > max_bytes)


# The checks read Sentinel's clock through their module's utcnow. The examples
# are dated 2026-12-15 20:01:02Z, so the tests set this clock beside them.
CLOCK = [datetime(2026, 12, 15, 20, 1, 5, tzinfo=UTC)]
vars(l0r)["utcnow"] = lambda: CLOCK[0]


def at_clock(seconds_after_examples: float) -> None:
    """Set Sentinel's clock this many seconds after the examples' generated_at."""
    CLOCK[0] = datetime(2026, 12, 15, 20, 1, 2, tzinfo=UTC) + timedelta(
        seconds=seconds_after_examples
    )


BASE = "https://radome.example.test"
HEALTHZ, STATUS_URL = f"{BASE}/healthz", f"{BASE}/status"


def response(code: int, body: bytes = b"", headers: dict[str, str] | None = None) -> httpx.Response:
    """An httpx response as the shared client would return it."""
    return httpx.Response(
        code, content=body, headers=headers or {}, request=httpx.Request("GET", BASE)
    )


def run(check_obj: Any, http: FakeHttp) -> Any:
    """Run one check against the fake transport, with a timeout."""
    ctx = SimpleNamespace(http=http)
    return asyncio.run(asyncio.wait_for(check_obj.run(ctx), RUN_TIMEOUT_S))


def body_of(doc: dict[str, Any]) -> bytes:
    """Serialize as Radome does."""
    return json.dumps(doc, allow_nan=False).encode()


def shifted(doc: dict[str, Any], seconds: int) -> dict[str, Any]:
    """The same document, generated `seconds` later."""
    out = copy.deepcopy(doc)
    when = datetime.fromisoformat(out["generated_at"]) + timedelta(seconds=seconds)
    out["generated_at"] = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    return out


def test_labels() -> None:
    """Each check's label names its aspect, with the words format.ts uses."""
    print("\nlabels:")
    ids = sorted(c for c in CHECKS if c.startswith("layer0.radome."))
    # The same words as validation_tests/js/run_radome_labels.mjs, for format.ts.
    words = {
        "reach": "health endpoint",
        "status": "status document",
        "storage": "data storage",
        "db": "database",
        "catalog": "catalog",
        "mail": "mail",
        "backups": "backups",
        "disk": "disk",
        "logins": "sign-ins",
        "downloads": "downloads",
    }
    wrong = [
        f"{c} -> {pretty_check_label(c, 'radome')!r}"
        for c in ids
        if pretty_check_label(c, "radome") != f"Radome — {words[c.rsplit('.', 1)[-1]]}"
    ]
    check("each label names its aspect, as format.ts does", not wrong, "; ".join(wrong[:3]))


def test_registration() -> None:
    """Ten checks, wired so a failed fetch takes the single blame."""
    print("\nregistration:")
    ids = sorted(c for c in CHECKS if c.startswith("layer0.radome."))
    want = sorted(
        [l0r.REACH_ID, l0r.STATUS_ID, *[f"layer0.radome.{n}" for n in rs.EXPECTED_COMPONENTS]]
    )
    check("ten layer0.radome checks register", ids == want, str(ids))
    check("status depends on reach", CHECKS[l0r.STATUS_ID].depends_on == [l0r.REACH_ID])
    check(
        "each component depends on status",
        all(
            CHECKS[f"layer0.radome.{n}"].depends_on == [l0r.STATUS_ID]
            for n in rs.EXPECTED_COMPONENTS
        ),
    )
    check(
        "reach depends on Sentinel's DNS check",
        CHECKS[l0r.REACH_ID].depends_on == ["layer0.net.dns"],
    )
    check("Sentinel's DNS check registers on this profile", "layer0.net.dns" in CHECKS)
    deps = build_depends_on_index(CHECKS.values())
    down = {"layer0.net.dns": "fail", l0r.REACH_ID: "skip"}
    check(
        "a failed resolver demotes reach, status and the components",
        all(
            _find_unhealthy_ancestor(c, down, deps) == "layer0.net.dns"
            for c in (l0r.REACH_ID, l0r.STATUS_ID, "layer0.radome.disk")
        ),
    )
    down = {"layer0.net.dns": "pass", l0r.REACH_ID: "fail"}
    check(
        "a failed reach demotes status and the components, but not itself",
        _find_unhealthy_ancestor(l0r.REACH_ID, down, deps) is None
        and _find_unhealthy_ancestor("layer0.radome.disk", down, deps) == l0r.REACH_ID,
    )
    check(
        "all are L0 on the radome target",
        {(CHECKS[c].stage, CHECKS[c].target) for c in ids} == {("L0", "radome")},
    )
    check(
        "no component check outside the eight",
        raises(lambda: l0r.RadomeComponentCheck("queue", l0r.RadomeStatusCheck()), ValueError)
        is not None,
    )


def test_endpoints() -> None:
    """SENTINEL_RADOME_URL must be plain https."""
    print("\nthe URL setting:")
    ends = l0r.radome_endpoints("https://radome.example.test/")
    check("a trailing slash is dropped", ends.status == STATUS_URL and ends.healthz == HEALTHZ)
    check("the default port is 443", ends.port == 443 and ends.host == "radome.example.test")
    ends = l0r.radome_endpoints("https://radome.example.test:8443/data/")
    check(
        "a port and a path prefix are kept",
        ends.port == 8443 and ends.status == "https://radome.example.test:8443/data/status",
    )
    for bad in (
        "http://radome.example.test",
        "https://",
        "https://u:p@radome.example.test",
        "https://radome.example.test/?x=1",
        "https://radome.example.test/#x",
        "https://radome.example.test:99999",
        "radome.example.test",
        "",
        "https://u@radome.example.test",
        "https://:p@radome.example.test",
        "https://radome.exa\x00mple.test",
        "https://radome.example.test\n",
        "https://radome example.test",
        "https://radome" + chr(0xFF11) + ".example.test",  # a fullwidth digit one
        "https://radome.example.test:0",
    ):
        check(
            f"refused: {bad!r}",
            raises(partial(l0r.radome_endpoints, bad), ValueError) is not None,
        )


def test_status_check() -> None:
    """The status check's verdicts, and what it keeps for the components."""
    print("\nthe status check:")
    status = l0r.RadomeStatusCheck()
    http = FakeHttp()
    date = "Tue, 15 Dec 2026 20:01:05 GMT"
    http.answers[STATUS_URL] = response(200, body_of(example("all-pass")), {"date": date})
    at_clock(3)
    r = run(status, http)
    check("the document's lag is a metric", r.metrics.get("document_lag_s") == 3.0, str(r.metrics))
    check("all-pass is a pass", r.status == "pass", r.summary)
    check(
        "the summary counts the states",
        r.summary.startswith("8 components: 8 pass. Git 1a2b3c4"),
        r.summary,
    )
    url, kw = http.calls[-1]
    check("it sends the bearer token", kw["headers"]["Authorization"] == f"Bearer {TOKEN}")
    check("it doesn't follow redirects", kw["follow_redirects"] is False)
    check("it uses the 10 s timeout", kw["timeout"] is l0r.HTTP_TIMEOUT)
    check("it asks for an uncompressed body", kw["headers"]["Accept-Encoding"] == "identity")
    check("it reads at most 64 KiB", kw["max_bytes"] == 65_536, str(kw["max_bytes"]))
    check(
        "the timeout is 5 s to connect and 10 s per read",
        (l0r.HTTP_TIMEOUT.connect, l0r.HTTP_TIMEOUT.read) == (5.0, 10.0),
    )
    check("the Date skew is a metric", "date_skew_s" in r.metrics, str(r.metrics))
    check("git_sha is in the payload", r.payload["git_sha"] == "1a2b3c4")
    check("the document is kept", status.latest is not None and status.latest.document is not None)
    r = run(status, http)
    check(
        "the same document again fails as a replay",
        r.status == "fail" and "may be cached" in r.summary,
        r.summary,
    )
    check("and isn't kept", status.latest is not None and status.latest.document is None)
    http.answers[STATUS_URL] = response(200, body_of(shifted(example("storage-failed"), 60)))
    at_clock(63)
    r = run(status, http)
    check("a newer document passes again", r.status == "pass", r.summary)
    check("storage's failure is counted, not judged here", "1 fail" in r.summary, r.summary)
    extra = shifted(with_extras(example("all-pass")), 120)
    extra["components"]["queue"]["interval_s"] = 0
    http.answers[STATUS_URL] = response(200, body_of(extra))
    at_clock(123)
    r = run(status, http)
    check("a broken extra component warns", r.status == "warn" and "queue" in r.summary, r.summary)
    check(
        "and the document is still kept",
        status.latest is not None and status.latest.document is not None,
    )


def test_status_time() -> None:
    """generated_at against Sentinel's clock, and a replay rule that heals."""
    print("\nthe status check and the clocks:")
    status, http = l0r.RadomeStatusCheck(), FakeHttp()

    def answer(doc: dict[str, Any], clock_s: float, date: str = "") -> Any:
        http.answers[STATUS_URL] = response(200, body_of(doc), {"date": date} if date else {})
        at_clock(clock_s)
        return run(status, http)

    r = answer(example("all-pass"), 3, "Tue, 15 Dec 2026 20:01:05 +99999999999999999")
    check(
        "a Date header with an absurd zone is ignored, not raised",
        r.status == "pass" and "date_skew_s" not in r.metrics,
        r.summary,
    )
    r = answer(shifted(example("all-pass"), -62), 190)
    check(
        "an older stamp within 5 min passes, since Radome's clock may step back",
        r.status == "pass",
        r.summary,
    )
    r = answer(shifted(example("all-pass"), 600), 600 + 301)
    check(
        "a document 301 s behind Sentinel's clock fails",
        r.status == "fail" and "old by Sentinel's clock" in r.summary,
        r.summary,
    )
    check(
        "and isn't kept for the components",
        status.latest is not None and status.latest.document is None,
    )
    ahead = example("all-pass")
    ahead["generated_at"] = "2076-12-15T20:01:02Z"
    r = answer(ahead, 1000)
    check("a document 50 years ahead warns", r.status == "warn" and "ahead" in r.summary, r.summary)
    check(
        "and is kept, since its own order holds",
        status.latest is not None and status.latest.document is not None,
    )
    assert status.latest is not None
    check(
        "a document dated ahead adds no negative age",
        status.latest.lag_s == 0.0,
        str(status.latest.lag_s),
    )
    disk = run(l0r.RadomeComponentCheck("disk", status), FakeHttp())
    check(
        "and its components are judged, here stale by 50 years", disk.status == "fail", disk.summary
    )
    r = answer(shifted(example("all-pass"), 1000), 1003)
    check(
        "the next correct document passes, with no lasting replay alarm",
        r.status == "pass",
        r.summary,
    )
    test_alternating_cache()


def test_alternating_cache() -> None:
    """A cache alternating between two documents it already served, A, B, A."""
    status, http = l0r.RadomeStatusCheck(), FakeHttp()

    def answer(seconds: int, clock_s: float) -> Any:
        http.answers[STATUS_URL] = response(200, body_of(shifted(example("all-pass"), seconds)))
        at_clock(clock_s)
        return run(status, http)

    for seconds, clock_s in ((1000, 1003), (1060, 1063)):
        r = answer(seconds, clock_s)
        check(f"new document {seconds} passes", r.status == "pass", r.summary)
    r = answer(1000, 1123)
    check(
        "the first one again fails as a replay, though it isn't the last one",
        r.status == "fail" and "repeats a recent" in r.summary,
        r.summary,
    )
    r = answer(-50, 1300)
    check(
        "a new stamp past 5 min old still fails on the clock",
        r.status == "fail" and "old by Sentinel's clock" in r.summary,
        r.summary,
    )


def status_failures() -> list[tuple[str, object, str, str]]:
    """Answers the status check must refuse: label, answer, verdict, words in the summary."""
    # The chain a real lookup of a .invalid name raised on 2026-12-15.
    dns = httpx.ConnectError("[Errno -2] Name or service not known")
    dns.__cause__ = httpcore.ConnectError("[Errno -2] Name or service not known")
    dns.__cause__.__cause__ = socket.gaierror(-2, "Name or service not known")
    return [
        ("401", response(401), "fail", "refused the status token"),
        ("403", response(403), "fail", "check its /status allowlist"),
        (
            "302",
            response(302, headers={"location": "https://elsewhere.example/"}),
            "fail",
            "redirect",
        ),
        ("503", response(503), "fail", "HTTP 503"),
        ("a refused connection", httpx.ConnectError("Connection refused"), "fail", "didn't answer"),
        ("a read timeout", httpx.ReadTimeout("timed out"), "fail", "didn't answer"),
        ("a DNS failure", dns, "fail", "host name didn't resolve"),
        ("an HTML error page", response(200, b"<html>oops</html>"), "fail", "breaks the contract"),
        ("schema 2", response(200, body_of(mutate(("schema",), 2))), "error", "schema 2"),
        (
            "a missing component",
            response(200, body_of(mutate(("components", "db"), DELETE))),
            "fail",
            "missing db",
        ),
        *more_status_failures(),
    ]


def more_status_failures() -> list[tuple[str, object, str, str]]:
    """Failures past the transport: size, encoding, certificates, the deadline and body shape."""
    expired = ssl.SSLCertVerificationError(1, "certificate verify failed")
    expired.verify_message = "certificate has expired"
    tls = httpx.ConnectError("certificate verify failed")
    tls.__cause__ = expired
    body = body_of(example("all-pass"))
    oversize = body + b" " * (rs.MAX_DOCUMENT_BYTES + 1 - len(body))
    return [
        ("an oversize body", response(200, oversize), "fail", "byte limit"),
        (
            "a compressed body",
            response(200, gzip.compress(body), {"content-encoding": "gzip"}),
            "fail",
            "Content-Encoding 'gzip'",
        ),
        ("an expired certificate", tls, "fail", "failed verification (certificate has expired)"),
        ("the fetch deadline", TimeoutError(), "fail", "no complete answer within 20 s"),
        ("a URL httpx can't send", httpx.InvalidURL("bad host"), "error", "can't be sent"),
        ("a JSON number body", response(200, b"42"), "fail", "not a JSON object"),
        ("a JSON list body", response(200, b"[]"), "fail", "not a JSON object"),
        ("a JSON null body", response(200, b"null"), "fail", "not a JSON object"),
    ]


def test_status_failures() -> None:
    """Every failure is a verdict, never a raise, and nothing echoes the token."""
    print("\nthe status check's failures:")
    seen: list[Any] = []
    capture = Capture()
    logging.getLogger().addHandler(capture)
    logging.getLogger().setLevel(logging.DEBUG)
    for label, answer, want, words in status_failures():
        status, http = l0r.RadomeStatusCheck(), FakeHttp()
        http.answers[STATUS_URL] = answer
        r = run(status, http)
        seen.append(r)
        check(
            f"{label}: {want}, saying {words!r}",
            r.status == want and words in r.summary,
            f"{r.status}: {r.summary}",
        )
        check(
            f"{label}: no document kept",
            status.latest is not None
            and status.latest.document is None
            and status.latest.problem == r.summary,
        )
    dns_summary = seen[6].summary
    check(
        "a failed lookup stays a verdict, since the scheduler's DNS demote can't match it",
        not _summary_looks_like_dns(dns_summary),
        dns_summary,
    )
    seen.extend(settings_errors())
    logging.getLogger().removeHandler(capture)
    leaked = [
        r.summary
        for r in seen
        if TOKEN in r.summary or TOKEN in json.dumps(r.payload) or TOKEN in str(r.metrics)
    ]
    check("no summary, payload or metric holds the token", not leaked, "; ".join(leaked[:2]))
    logged = [rec.getMessage() for rec in capture.records if TOKEN in rec.getMessage()]
    check(f"no log line holds it ({len(capture.records)} lines)", not logged, "; ".join(logged[:2]))
    check("the settings' repr hides the token", TOKEN not in repr(vars(l0r)["SETTINGS"]))
    unstorable = [r.summary for r in seen if not storable(r)]
    check("every row can be stored", not unstorable, "; ".join(unstorable[:2]))


class Capture(logging.Handler):
    """Keeps every log record, unformatted."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def settings_errors() -> list[Any]:
    """A bad token or URL is an error, with no request sent."""
    # The module read SETTINGS at import, so the test swaps its own reference.
    module_names = vars(l0r)
    original = module_names["SETTINGS"]
    results: list[Any] = []
    for label, settings in (
        ("no token", dataclasses.replace(original, radome_token="")),
        ("a token with a newline", dataclasses.replace(original, radome_token="a\nb")),
        ("an http URL", dataclasses.replace(original, radome_url="http://radome.example.test")),
    ):
        status, http = l0r.RadomeStatusCheck(), FakeHttp()
        module_names["SETTINGS"] = settings
        try:
            r = run(status, http)
        finally:
            module_names["SETTINGS"] = original
        results.append(r)
        check(
            f"{label}: error, and no request sent",
            r.status == "error" and not http.calls,
            r.summary,
        )
    return results


def test_refusal_wording() -> None:
    """The edges of the redirect range."""
    print("\nrefusal wording:")
    for code, words in (
        (299, "HTTP 299"),
        (300, "a redirect"),
        (399, "a redirect"),
        (400, "HTTP 400"),
    ):
        got = l0r.refusal_summary(code)
        check(
            f"HTTP {code} reads as {words!r}",
            words in got and ("redirect" in got) == (300 <= code < 400),
            got,
        )


def test_replay_memory() -> None:
    """The replay rule remembers the last 16 accepted stamps, no more and no fewer."""
    print("\nthe replay memory:")
    status, http = l0r.RadomeStatusCheck(), FakeHttp()
    for i in range(17):
        http.answers[STATUS_URL] = response(200, body_of(shifted(example("all-pass"), 10 * i)))
        at_clock(10 * i + 3)
        _ = run(status, http)
    for i, want in ((1, "fail"), (0, "pass")):
        http.answers[STATUS_URL] = response(200, body_of(shifted(example("all-pass"), 10 * i)))
        at_clock(173)
        r = run(status, http)
        check(
            f"after 17 documents, the stamp of document {i} reads as {want}",
            r.status == want,
            r.summary,
        )


def test_status_raise() -> None:
    """A run that raises leaves no document for the components."""
    status, http = l0r.RadomeStatusCheck(), FakeHttp()
    http.answers[STATUS_URL] = RuntimeError("an unexpected fault")
    raised = raises(partial(run, status, http), RuntimeError)
    check(
        "a run that raises drops the kept document, so no component judges an old one",
        raised is not None and status.latest is not None and status.latest.document is None,
    )


def storable(result: Any) -> bool:
    """Whether Postgres can take the row: UTF-8 text with no NUL, and JSON with no \\u0000."""
    try:
        text = result.summary + json.dumps(result.payload) + json.dumps(result.metrics)
        _ = text.encode("utf-8")
    except (UnicodeEncodeError, TypeError, ValueError):
        return False
    return "\x00" not in text and "\\u0000" not in text


def test_component_check() -> None:
    """The components judge the kept document, and skip without one."""
    print("\nthe component checks:")
    status = l0r.RadomeStatusCheck()
    disk = l0r.RadomeComponentCheck("disk", status)
    r = run(disk, FakeHttp())
    check(
        "before any status run: an inconclusive skip",
        r.status == "skip" and is_inconclusive(r.status, r.payload),
        r.summary,
    )
    http = FakeHttp()
    http.answers[STATUS_URL] = response(401)
    _ = run(status, http)
    r = run(disk, FakeHttp())
    check(
        "after a failed fetch: an inconclusive skip naming the cause",
        r.status == "skip"
        and is_inconclusive(r.status, r.payload)
        and "refused the status token" in r.summary,
        r.summary,
    )
    http.answers[STATUS_URL] = response(200, body_of(example("component-stale")))
    at_clock(3)
    _ = run(status, http)
    r = run(disk, FakeHttp())
    check("a stale disk fails", r.status == "fail" and r.summary.startswith("stale"), r.summary)
    age = r.metrics.get(rs.MEASURED_AGE_METRIC, 0.0)
    check(
        "its age on arrival is a metric (2,722 s plus the 3 s lag)", age == 2725.0, str(r.metrics)
    )
    check("Radome's metrics carry over", r.metrics.get("used_pct") == 23.4)
    db = l0r.RadomeComponentCheck("db", status)
    r = run(db, FakeHttp())
    check(
        "a fresh db passes with Radome's message",
        r.status == "pass" and r.summary == "Postgres answered in 2 ms",
        r.summary,
    )
    test_component_held(db, status)


def test_component_held(db: Any, status: Any) -> None:
    """Age counts the document's lag on arrival, and holding it only gates its use."""
    assert status.latest is not None
    # A whole number of seconds, because the real clock's fraction can round 90 s up past the limit.
    fetch = dataclasses.replace(status.latest, at=1000.0)
    for held, want in ((89, "pass"), (90, "pass"), (91, "skip")):
        r = db._judge(fetch, fetch.at + held)
        check(f"db judged {held} s after the fetch: {want}", r.status == want, r.summary)
    late_skip = db._judge(fetch, fetch.at + 91)
    check("and the skip is inconclusive", is_inconclusive(late_skip.status, late_skip.payload))
    # db was measured 31 s before the document, with a 60 s interval, so 180 s is its limit.
    for lag, want in ((149, "pass"), (150, "fail")):
        late = dataclasses.replace(fetch, lag_s=float(lag))
        r = db._judge(late, late.at)
        check(f"db in a document {lag} s old on arrival: {want}", r.status == want, r.summary)
    # Sentinel samples once a minute. When held time counted toward age, a 10 s interval
    # failed 59 % of healthy runs.
    doc = example("all-pass")
    doc["components"]["db"]["interval_s"] = 10
    doc["components"]["db"]["checked_at"] = "2026-12-15T20:00:57Z"
    quick = l0r.StatusFetch(fetch.at, rs.parse_document(doc), "", 0.0)
    r = db._judge(quick, quick.at + 89)
    check(
        "a 10 s interval read 5 s before the document passes 89 s later",
        r.status == "pass",
        r.summary,
    )


def test_reach_check() -> None:
    """/healthz and the certificate."""
    print("\nthe reach check:")
    at_clock(3)
    now = CLOCK[0]
    cases: list[tuple[str, object, Callable[[str, int], datetime], str]] = [
        ("200 and 90 days", response(200), lambda h, p: now + timedelta(days=90), "pass"),
        ("200 and 31 days", response(200), lambda h, p: now + timedelta(days=31), "pass"),
        ("200 and 30 days", response(200), lambda h, p: now + timedelta(days=30), "warn"),
        ("200 and 29 days", response(200), lambda h, p: now + timedelta(days=29), "warn"),
        ("503", response(503), lambda h, p: now + timedelta(days=90), "fail"),
        (
            "a URL httpx can't send",
            httpx.InvalidURL("bad host"),
            lambda h, p: now + timedelta(days=90),
            "error",
        ),
        (
            "a refused connection",
            httpx.ConnectError("Connection refused"),
            lambda h, p: now + timedelta(days=90),
            "fail",
        ),
    ]

    def bad_handshake(host: str, port: int) -> datetime:
        error = ssl.SSLCertVerificationError(1, "certificate verify failed")
        error.verify_message = "Hostname mismatch"
        raise error

    cases.append(("200 and a failed handshake", response(200), bad_handshake, "fail"))
    http = FakeHttp()
    summaries: dict[str, str] = {}
    for label, answer, expiry, want in cases:
        http = FakeHttp()
        http.answers[HEALTHZ] = answer
        r = run(l0r.RadomeReachCheck(expiry=expiry), http)
        summaries[label] = r.summary
        check(f"{label}: {want}", r.status == want, r.summary)
    handshake = summaries["200 and a failed handshake"]
    check("the handshake failure names its cause", "Hostname mismatch" in handshake, handshake)
    url, kw = http.calls[-1]
    check("/healthz goes without the token", "Authorization" not in kw["headers"], str(kw))
    check("/healthz doesn't follow redirects", kw["follow_redirects"] is False)
    check(
        "/healthz asks for an uncompressed body",
        kw["headers"].get("Accept-Encoding") == "identity",
        str(kw),
    )
    check("/healthz reads at most 4 KiB", kw["max_bytes"] == 4096, str(kw["max_bytes"]))
    http = FakeHttp()
    http.answers[HEALTHZ] = response(200)
    r = run(l0r.RadomeReachCheck(expiry=lambda h, p: now + timedelta(days=90)), http)
    check(
        "the certificate's days are a metric",
        r.metrics.get("days_until_expiry") == 90.0,
        str(r.metrics),
    )


def test_scheduler_seam() -> None:
    """The scheduler's DNS demote leaves Radome's rows alone and still works for others."""
    print("\nthe scheduler's DNS demote:")
    scheduler = Scheduler.__new__(Scheduler)  # the method reads no instance state
    message = "share probe failed: Name or service not known"
    for cid in sorted(c for c in CHECKS if c.startswith("layer0.radome.")):
        result = CheckResult(
            check_id=cid,
            target="radome",
            stage="L0",
            status="fail",
            started_at=CLOCK[0],
            finished_at=CLOCK[0],
            summary=message,
        )
        kept = scheduler._maybe_downgrade_for_dns_summary(CHECKS[cid], result)
        check(f"{cid}: a DNS phrase in its summary stays a fail", kept.status == "fail")

    class Plain(Check):
        id = "layer1.product.plain"

    result = CheckResult(
        check_id=Plain.id,
        target="x",
        stage="L1",
        status="fail",
        started_at=CLOCK[0],
        finished_at=CLOCK[0],
        summary=message,
    )
    demoted = scheduler._maybe_downgrade_for_dns_summary(Plain(), result)
    check(
        "another check's DNS phrase is still demoted",
        demoted.status == "skip" and is_inconclusive(demoted.status, demoted.payload),
    )
    # Tests elsewhere pass stand-ins that aren't Check subclasses.
    stand_in = cast("Check", SimpleNamespace(id=Plain.id))
    demoted = scheduler._maybe_downgrade_for_dns_summary(stand_in, result)
    check("a stand-in without the attribute is demoted as before", demoted.status == "skip")


def test_deadline() -> None:
    """A fetch that never finishes ends at the deadline as a fail."""
    print("\nthe fetch deadline:")
    names = vars(l0r)
    original = names["FETCH_DEADLINE_S"]
    names["FETCH_DEADLINE_S"] = 0.2
    try:
        for check_obj, url in (
            (l0r.RadomeStatusCheck(), STATUS_URL),
            (l0r.RadomeReachCheck(), HEALTHZ),
        ):
            http = FakeHttp()
            http.answers[url] = HANG
            started = time.monotonic()
            r = run(check_obj, http)
            took = time.monotonic() - started
            check(
                f"{check_obj.id}: fails within the deadline ({took:.2f} s)",
                r.status == "fail" and took < 2.0 and "within 0.2 s" in r.summary,
                r.summary,
            )
    finally:
        names["FETCH_DEADLINE_S"] = original


def test_contract_copy() -> None:
    """The copies match Radome's contract, when its checkout is given."""
    print("\nthe copied contract files:")
    source = os.environ.get("RADOME_CONTRACT")
    if not source:
        print("  skip  RADOME_CONTRACT not set, so the copies weren't compared")
        return
    names = ["status.schema.json", *[f"examples/status-{n}.json" for n in EXAMPLES]]
    for name in names:
        theirs = Path(source) / name
        check(
            f"{name} matches Radome's",
            theirs.is_file() and theirs.read_bytes() == (CONTRACT / name).read_bytes(),
        )


def main() -> int:
    """Run every test and report."""
    for test in (
        test_examples,
        test_leniency,
        test_agreement,
        test_stricter_than_schema,
        test_storable_text,
        test_rules,
        test_labels,
        test_registration,
        test_endpoints,
        test_status_check,
        test_status_time,
        test_status_failures,
        test_refusal_wording,
        test_replay_memory,
        test_status_raise,
        test_component_check,
        test_reach_check,
        test_scheduler_seam,
        test_deadline,
        test_contract_copy,
    ):
        test()
    if failures:
        print(f"\n{len(failures)} FAILED: {', '.join(failures)}")
        return 1
    print("\nall radome status assertions passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
