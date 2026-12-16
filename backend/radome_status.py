"""Radome's /status document: the fields Sentinel reads and the rules that judge them.

Radome, the login-gated data download site, judges its own components and
reports them in one document (wiki plans/118-, "Monitoring and Sentinel").
Sentinel adds freshness, reachability, and the alert routing. The contract is
a JSON Schema in Radome's repo, copied with its examples to
validation_tests/fixtures/radome_status/, and the tests run this parser and the
schema over the same files.

The parser is strict on the fields it reads and lenient on the rest. A field
it reads that is missing, of the wrong type, or out of range breaks the
document, and the error names the field. A field it doesn't read is recorded
by name and changes no verdict, so Radome can add one in either deploy order.
An extra component is parsed like the eight expected ones, but a broken extra
one is reported on its own and never hides the eight. A different `schema`
major is its own error, because every field may mean something else under it.

It reads no network and no clock, so each rule runs in a test.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from collections.abc import Collection
from typing import Final, Literal

SCHEMA_MAJOR: Final = 1
SERVICE: Final = "radome"
EXPECTED_COMPONENTS: Final = (
    "storage",
    "db",
    "catalog",
    "mail",
    "backups",
    "disk",
    "logins",
    "downloads",
)
# A component last measured more than this many of its own intervals before
# the document fails as stale, whatever it reports. Plan 118's starting rule,
# to be checked against a week of observed ages.
STALE_FACTOR: Final = 3
# Radome stamps whole seconds, so one measurement can round to a second after
# the document that reports it. Past that, one clock can't give the order.
STAMP_RESOLUTION_S: Final = 1.0
# How far generated_at may sit from Sentinel's clock. Radome stamps it per
# request and answers within the 20 s fetch deadline, and both hosts keep NTP
# time, so a gap past 5 min is a replayed document or a broken clock. A
# starting bound, to be checked against the document_lag_s metric.
DOCUMENT_LAG_LIMIT_S: Final = 300.0
# The document is about 2.3 KB, and the schema caps a component at 16 metrics
# and a 200-character message.
MAX_DOCUMENT_BYTES: Final = 65_536
MAX_MESSAGE_CHARS: Final = 200
MAX_METRICS: Final = 16
# An interval of a day at most, so a bad one can't switch the stale rule off.
MAX_INTERVAL_S: Final = 86_400
# 2^53 - 1, past which a float no longer holds every integer.
MAX_METRIC_MAGNITUDE: Final = 9_007_199_254_740_991
# The check puts this name in each component's metrics, and the contract
# reserves it.
MEASURED_AGE_METRIC: Final = "measured_age_s"

State = Literal["pass", "warn", "fail", "unknown"]
Verdict = Literal["pass", "warn", "fail"]

_STATES: Final[dict[str, State]] = {
    "pass": "pass",
    "warn": "warn",
    "fail": "fail",
    "unknown": "unknown",
}
# `unknown` warns and never passes: Radome hasn't measured the component, so
# nothing says it works.
STATE_VERDICT: Final[dict[State, Verdict]] = {
    "pass": "pass",
    "warn": "warn",
    "fail": "fail",
    "unknown": "warn",
}

_TOP_FIELDS: Final = frozenset(
    {"schema", "service", "git_sha", "generated_at", "started_at", "components"}
)
_COMPONENT_FIELDS: Final = frozenset(
    {"state", "message", "checked_at", "since", "interval_s", "metrics"}
)
_MAX_RECORDED_NAMES: Final = 16
_MAX_SHOWN_CHARS: Final = 64

# Matched with fullmatch, because re's `$` also matches before a final
# newline. [0-9] rather than \d, which matches any Unicode digit in a str.
_GIT_SHA: Final = re.compile(r"[0-9a-f]{7,40}")
_UTC_TIME: Final = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
)
_COMPONENT_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,31}")
_METRIC_NAME: Final = re.compile(r"[a-z][a-z0-9_]{0,47}")
# No control characters (CR and LF among them) and no lone surrogates.
# Postgres text can't hold NUL, and a surrogate can't be encoded as UTF-8, so
# either would make the check's row unstorable.
_ONE_LINE: Final = re.compile(r"[^\x00-\x1f\x7f\ud800-\udfff]*")


class StatusError(ValueError):
    """A status document that breaks the contract. The message names the field."""


class SchemaMajorError(StatusError):
    """A status document at a `schema` major this parser doesn't read."""


@dataclass(frozen=True)
class Component:
    """One component as Radome reported it."""

    name: str
    state: State
    message: str
    checked_at: datetime
    since: datetime
    interval_s: int
    metrics: dict[str, float]
    unknown_fields: tuple[str, ...]


@dataclass(frozen=True)
class StatusDocument:
    """The fields of one /status document that Sentinel reads.

    `components` holds the eight expected components and any valid extra
    ones. `broken_extras` maps an extra component that breaks the contract to
    the reason, and `unknown_fields` names the top-level fields not read.
    """

    git_sha: str
    generated_at: datetime
    started_at: datetime
    components: dict[str, Component]
    broken_extras: dict[str, str]
    unknown_fields: tuple[str, ...]

    def extra_components(self) -> tuple[str, ...]:
        """Name the valid components outside EXPECTED_COMPONENTS, sorted."""
        return tuple(sorted(n for n in self.components if n not in EXPECTED_COMPONENTS))


def decode_document(body: bytes) -> object:
    """Decode a /status body as strict JSON.

    Stricter than json.loads where the schema can't see the difference once
    Python has parsed the text: NaN and Infinity tokens, a number too large
    for a float (json reads 1e400 as inf), and a key repeated in one object
    (json keeps the last one).

    Args:
        body: The response body.

    Returns:
        The parsed JSON value.

    Raises:
        StatusError: For a body over MAX_DOCUMENT_BYTES, not UTF-8, not JSON,
            nested too deeply to read, or holding one of the values above.
    """
    if len(body) > MAX_DOCUMENT_BYTES:
        raise StatusError(
            f"document is {len(body)} bytes, over the {MAX_DOCUMENT_BYTES} byte limit"
        )
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as e:
        raise StatusError("document is not UTF-8") from e
    try:
        return json.loads(
            text,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_keys,
        )
    except StatusError:
        raise
    except RecursionError as e:
        raise StatusError("document nests too deeply to read") from e
    except json.JSONDecodeError as e:
        raise StatusError(f"document is not JSON: {e.msg} at line {e.lineno}") from e
    except ValueError as e:
        # An integer past the interpreter's digit limit.
        raise StatusError(f"document holds a number json can't read: {e}") from e


def parse_document(doc: object) -> StatusDocument:
    """Read the fields Sentinel judges out of a decoded /status document.

    Args:
        doc: The document as decode_document returned it.

    Returns:
        The parsed document.

    Raises:
        SchemaMajorError: If `schema` is a number other than SCHEMA_MAJOR.
        StatusError: If a field this reads is missing, of the wrong type, or
            out of range, or an expected component is missing or broken.
    """
    if not isinstance(doc, dict):
        raise StatusError("document is not a JSON object")
    # First, since another major may change what the other fields mean.
    _check_schema(_require(doc, "schema", ""))
    service = _require(doc, "service", "")
    if service != SERVICE:
        raise StatusError(f"service must be {SERVICE!r}, got {_show(service)}")
    git_sha = _require(doc, "git_sha", "")
    if not isinstance(git_sha, str) or not _GIT_SHA.fullmatch(git_sha):
        raise StatusError(f"git_sha must be 7 to 40 lowercase hex digits, got {_show(git_sha)}")
    generated_at = _utc_time("generated_at", _require(doc, "generated_at", ""))
    started_at = _utc_time("started_at", _require(doc, "started_at", ""))
    components, broken = _parse_components(_require(doc, "components", ""))
    return StatusDocument(
        git_sha=git_sha,
        generated_at=generated_at,
        started_at=started_at,
        components=components,
        broken_extras=broken,
        unknown_fields=_unknown_names(doc, _TOP_FIELDS),
    )


def measured_age_s(doc: StatusDocument, component: Component) -> float:
    """Seconds from the component's last measurement to the document.

    Both times come from Radome's clock, so clock skew between the hosts
    can't enter. Negative when Radome dated the measurement after the document.
    """
    return (doc.generated_at - component.checked_at).total_seconds()


def judge_component(
    doc: StatusDocument, component: Component, lag_s: float = 0.0
) -> tuple[Verdict, str]:
    """Give one component's verdict and summary line, as of the document's arrival.

    Staleness beats the reported state, because a stale pass is the
    dangerous case: a worker that died keeps reporting its last pass. The
    age runs from the measurement to when Sentinel received the document, so
    a document that was already old on arrival can't vouch for a reading.
    A measurement dated after its document also fails, since its age can't
    be known and it would otherwise never go stale.

    Args:
        doc: The document the component came from.
        component: The component.
        lag_s: How far Sentinel's clock was past generated_at when the
            document arrived, at least 0 (a document dated ahead adds none).

    Returns:
        The verdict, and a summary that starts with Radome's own message
        unless the component is stale or misdated.

    Raises:
        ValueError: If `lag_s` is negative or NaN.
    """
    if not lag_s >= 0:
        raise ValueError(f"lag_s must be at least 0, got {lag_s}")
    ahead = -measured_age_s(doc, component)
    if ahead > STAMP_RESOLUTION_S:
        return "fail", (
            f"misdated: says {component.state}, but was measured {_duration(ahead)}"
            f" after the document that reports it"
        )
    age = measured_age_s(doc, component) + lag_s
    limit = STALE_FACTOR * component.interval_s
    if age > limit:
        return "fail", (
            f"stale: says {component.state}, but was last measured"
            f" {_duration(age)} before Sentinel read it, past {STALE_FACTOR}"
            f" intervals ({_duration(limit)})"
        )
    verdict = STATE_VERDICT[component.state]
    if component.state == "unknown":
        return verdict, f"unknown: {component.message}"
    if verdict == "pass":
        return verdict, component.message
    return verdict, f"{component.message} (since {component.since:%Y-%m-%d %H:%M}Z)"


def is_replay(seen: Collection[datetime], doc: StatusDocument) -> bool:
    """Tell whether the document repeats one accepted recently.

    Radome stamps generated_at per request, so a stamp seen before is a
    cached or replayed answer, even when a cache alternates between several
    old ones. A new stamp older than the last isn't a replay: Radome's clock
    may have stepped back. Its components are judged by their age on arrival,
    and judge_document_time catches a document far behind Sentinel's clock.

    Args:
        seen: The generated_at stamps of recently accepted documents.
        doc: The document just read.

    Returns:
        True when `doc` carries a stamp in `seen`.
    """
    return doc.generated_at in seen


def judge_document_time(doc: StatusDocument, now: datetime) -> tuple[Verdict, str] | None:
    """Judge generated_at against Sentinel's clock.

    Args:
        doc: The document just read.
        now: Sentinel's time when the answer arrived, timezone-aware.

    Returns:
        None when generated_at is within DOCUMENT_LAG_LIMIT_S of `now`.
        Otherwise fail for a document that far behind, which may be cached and
        whose components aren't judged, or warn for one that far ahead, whose
        components keep their own order on Radome's clock.

    Raises:
        ValueError: If `now` has no timezone.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    lag = (now - doc.generated_at).total_seconds()
    if lag > DOCUMENT_LAG_LIMIT_S:
        return "fail", (
            f"the document is {_duration(lag)} old by Sentinel's clock, past"
            f" {_duration(DOCUMENT_LAG_LIMIT_S)}, so /status may be cached or Radome's"
            f" clock is behind"
        )
    if lag < -DOCUMENT_LAG_LIMIT_S:
        return "warn", (
            f"Radome's clock runs {_duration(-lag)} ahead of Sentinel's, past"
            f" {_duration(DOCUMENT_LAG_LIMIT_S)}"
        )
    return None


def _check_schema(value: object) -> None:
    """Accept SCHEMA_MAJOR, written as an integer or an integral float as JSON Schema does."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise StatusError(f"schema must be an integer, got {_show(value)}")
    if isinstance(value, float) and not value.is_integer():
        raise StatusError(f"schema must be an integer, got {_show(value)}")
    if value != SCHEMA_MAJOR:
        raise SchemaMajorError(
            f"schema {_show(value)} is a major this Sentinel can't read (it reads {SCHEMA_MAJOR})"
        )


def _parse_components(value: object) -> tuple[dict[str, Component], dict[str, str]]:
    """Parse the components, strictly for the expected ones.

    Returns:
        The parsed components, and the broken extra ones with their reasons.

    Raises:
        StatusError: If `components` is not an object, or an expected
            component is missing or broken.
    """
    if not isinstance(value, dict):
        raise StatusError(f"components must be an object, got {_show(value)}")
    missing = [n for n in EXPECTED_COMPONENTS if n not in value]
    if missing:
        raise StatusError(f"components is missing {', '.join(missing)}")
    parsed = {n: _parse_component(n, value[n]) for n in EXPECTED_COMPONENTS}
    broken: dict[str, str] = {}
    # Bounded by the document size.
    for name, body in value.items():
        if name in parsed:
            continue
        shown = name[:_MAX_SHOWN_CHARS]
        if not _COMPONENT_NAME.fullmatch(name):
            reason = "name must be 1 to 32 of a-z, 0-9 and _, starting with a letter"
            broken[_show(name)] = reason
            continue
        try:
            parsed[name] = _parse_component(name, body)
        except StatusError as e:
            broken[shown] = str(e)
    return parsed, dict(sorted(broken.items())[:_MAX_RECORDED_NAMES])


def _parse_component(name: str, value: object) -> Component:
    """Parse one component, naming the field that breaks the contract."""
    where = f"components.{name}"
    if not isinstance(value, dict):
        raise StatusError(f"{where} must be an object, got {_show(value)}")
    state = _require(value, "state", where)
    if not isinstance(state, str) or state not in _STATES:
        raise StatusError(f"{where}.state must be pass, warn, fail or unknown, got {_show(state)}")
    return Component(
        name=name,
        state=_STATES[state],
        message=_message(f"{where}.message", _require(value, "message", where)),
        checked_at=_utc_time(f"{where}.checked_at", _require(value, "checked_at", where)),
        since=_utc_time(f"{where}.since", _require(value, "since", where)),
        interval_s=_interval(f"{where}.interval_s", _require(value, "interval_s", where)),
        metrics=_metrics(f"{where}.metrics", _require(value, "metrics", where)),
        unknown_fields=_unknown_names(value, _COMPONENT_FIELDS),
    )


def _message(where: str, value: object) -> str:
    """Accept one line of 1 to MAX_MESSAGE_CHARS characters, with no control characters."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= MAX_MESSAGE_CHARS
        or not _ONE_LINE.fullmatch(value)
    ):
        raise StatusError(
            f"{where} must be one line of 1 to {MAX_MESSAGE_CHARS} characters with no"
            f" control characters, got {_show(value)}"
        )
    return value


def _interval(where: str, value: object) -> int:
    """Accept an integer from 1 to MAX_INTERVAL_S, or an integral float as JSON Schema does."""
    wrong = f"{where} must be an integer from 1 to {MAX_INTERVAL_S}, got {_show(value)}"
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise StatusError(wrong)
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        raise StatusError(wrong)
    if not 1 <= value <= MAX_INTERVAL_S:
        raise StatusError(wrong)
    return int(value)


def _metrics(where: str, value: object) -> dict[str, float]:
    """Accept up to MAX_METRICS numbers within MAX_METRIC_MAGNITUDE under snake_case names."""
    if not isinstance(value, dict):
        raise StatusError(f"{where} must be an object, got {_show(value)}")
    if len(value) > MAX_METRICS:
        raise StatusError(f"{where} has {len(value)} metrics, over the limit of {MAX_METRICS}")
    out: dict[str, float] = {}
    for key, number in value.items():
        if not _METRIC_NAME.fullmatch(key):
            raise StatusError(f"{where} has a metric named {_show(key)}, which isn't snake_case")
        if key == MEASURED_AGE_METRIC:
            raise StatusError(f"{where} uses {MEASURED_AGE_METRIC}, which Sentinel reserves")
        if isinstance(number, bool) or not isinstance(number, int | float):
            raise StatusError(f"{where}.{key} must be a number, got {_show(number)}")
        # Compared before float(), so a huge int can't overflow, and NaN, for
        # which every comparison is false, fails here too.
        if not -MAX_METRIC_MAGNITUDE <= number <= MAX_METRIC_MAGNITUDE:
            raise StatusError(
                f"{where}.{key} must be within {MAX_METRIC_MAGNITUDE}, got {_show(number)}"
            )
        out[key] = float(number)
    return out


def _utc_time(where: str, value: object) -> datetime:
    """Parse an RFC 3339 UTC time ending in Z, with at most 6 fraction digits."""
    if not isinstance(value, str) or not _UTC_TIME.fullmatch(value):
        raise StatusError(
            f"{where} must be a UTC time like 2026-12-15T20:01:02Z, got {_show(value)}"
        )
    try:
        return datetime.fromisoformat(value)
    except ValueError as e:
        raise StatusError(f"{where} is not a real time, got {_show(value)}") from e


def _require(obj: dict[str, object], key: str, where: str) -> object:
    """Return obj[key], or raise naming the missing field."""
    if key not in obj:
        raise StatusError(f"{where + '.' if where else ''}{key} is missing")
    return obj[key]


def _unknown_names(obj: dict[str, object], known: frozenset[str]) -> tuple[str, ...]:
    """Name the fields not read, sorted, at most _MAX_RECORDED_NAMES and each cut short.

    The names are written in ASCII escapes, since a name is any JSON string,
    and NUL or a lone surrogate would make the check's row unstorable.
    """
    names = sorted(k for k in obj if k not in known)
    return tuple(ascii(n)[1:-1][:_MAX_SHOWN_CHARS] for n in names[:_MAX_RECORDED_NAMES])


def _show(value: object) -> str:
    """Show a value from the document in an error, cut short."""
    text = repr(value)
    return text if len(text) <= _MAX_SHOWN_CHARS else text[: _MAX_SHOWN_CHARS - 3] + "..."


def _duration(seconds: float) -> str:
    """Write a span in the unit that reads best: s, min or h."""
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def _refuse_constant(token: str) -> float:
    """Refuse the NaN and Infinity tokens, which JSON doesn't have."""
    raise StatusError(f"document holds {token}, which JSON doesn't allow")


def _finite_float(token: str) -> float:
    """Parse a JSON number with a fraction or exponent, refusing one past a float's range."""
    value = float(token)
    if not math.isfinite(value):
        raise StatusError(f"document holds {token[:_MAX_SHOWN_CHARS]}, past a float's range")
    return value


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build an object, refusing a key that appears twice."""
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise StatusError(f"document repeats the key {_show(key)} in one object")
        out[key] = value
    return out
