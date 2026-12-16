"""Layer 0: Radome, the data download site, read through its /healthz and /status.

Radome judges its own components and reports them in /status (wiki
plans/118-, "Monitoring and Sentinel"). These checks add what Radome can't
see from inside: whether it answers from here, how near its certificate is to
expiry, and whether each component's reading is fresh.

``layer0.radome.reach`` fetches the public /healthz and reads the
certificate's expiry from a TLS handshake, the same certificate users get.

``layer0.radome.status`` fetches /status with the status token and parses it
with ``backend.radome_status``. It is the only check that fetches /status, so
a failed fetch takes the single blame, and it keeps the document for the
component checks.

``layer0.radome.<component>`` judges one of the eight expected components
from that document. Pass, warn and fail carry over, unknown warns, and a
reading older than three of its intervals fails as stale.

They register only when SENTINEL_RADOME_URL is set.
"""

from __future__ import annotations

import asyncio
import re
import socket
import ssl
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

import httpx
from typing_extensions import override

from ..config import SETTINGS  # noqa: TID252  the package imports relatively
from ..errors import humanize_error  # noqa: TID252  the package imports relatively
from ..radome_status import (  # noqa: TID252  the package imports relatively
    EXPECTED_COMPONENTS,
    MAX_DOCUMENT_BYTES,
    MEASURED_AGE_METRIC,
    SchemaMajorError,
    StatusDocument,
    StatusError,
    decode_document,
    is_replay,
    judge_component,
    judge_document_time,
    measured_age_s,
    parse_document,
)
from ..registry import register  # noqa: TID252  the package imports relatively
from .base import Check, CheckResult, Status, utcnow
from .transports.http import BoundedResponse

if TYPE_CHECKING:
    from .transports import CheckContext

REACH_ID: Final = "layer0.radome.reach"
STATUS_ID: Final = "layer0.radome.status"
TARGET: Final = "radome"
CADENCE_S: Final = 60
# Radome is on campus and answers /status from Postgres. radarca's slow tail
# set the shared client's 50 s, and a campus answer slower than 10 s is a
# fault of its own.
HTTP_TIMEOUT: Final = httpx.Timeout(10.0, connect=5.0)
# The whole fetch, body included. httpx's timeouts are per read, so a server
# that trickles a byte every few seconds would otherwise hold a check forever.
FETCH_DEADLINE_S: Final = 20.0
TLS_TIMEOUT_S: Final = 10.0
# Same floor as layer0.tls.cert, for the same ACME renewal pattern.
TLS_DAYS_FLOOR: Final = 30
# /healthz answers with a word or two, and nothing in it is read.
HEALTHZ_MAX_BYTES: Final = 4096
# How long a component check may use the status check's newest document.
# The components are judged as of the document's arrival, so this only says
# whether that judgment is recent enough to report, and a reading can be up to
# 3 intervals plus this old when its row is written. Answers arrive at most one
# cycle, its 5 % jitter, and one fetch deadline apart (83 s), and 7 s is margin.
DOCUMENT_WINDOW_S: Final = CADENCE_S + FETCH_DEADLINE_S + 10
# Recent stamps the replay rule remembers: a quarter hour of 60 s fetches.
REPLAY_MEMORY: Final = 16
# RFC 6750's b64token. Anything else can't go in the header as it is.
_BEARER_TOKEN: Final = re.compile(r"[A-Za-z0-9._~+/-]+=*")
# A DNS name or an IP literal, as urlsplit lowercases it. httpx refuses
# anything else, such as a fullwidth digit, by raising out of the request.
_HOSTNAME: Final = re.compile(r"[a-z0-9.-]+|[0-9a-f:.]+")
_MAX_LISTED: Final = 16
# Sentinel's own resolver. Reach depends on it, so a lookup that fails while
# the resolver works is Radome's record and stays a verdict.
DNS_CHECK_ID: Final = "layer0.net.dns"


@dataclass(frozen=True)
class Endpoints:
    """Where the checks connect, built from SENTINEL_RADOME_URL."""

    host: str
    port: int
    healthz: str
    status: str


@dataclass
class Reading:
    """One check's verdict, before it goes into a CheckResult."""

    status: Status
    summary: str
    payload: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)
    document: StatusDocument | None = None


@dataclass(frozen=True)
class StatusFetch:
    """The status check's newest reading, kept for the component checks.

    `at` is time.monotonic() when the answer arrived, `problem` says why there
    is no document, and `lag_s` is how far Sentinel's clock was past the
    document's generated_at on arrival, at least 0.
    """

    at: float
    document: StatusDocument | None
    problem: str
    lag_s: float


def radome_endpoints(base_url: str) -> Endpoints:
    """Build the URLs the checks fetch.

    Args:
        base_url: SENTINEL_RADOME_URL, such as https://data.example.edu.

    Returns:
        The host, port, and the two endpoint URLs.

    Raises:
        ValueError: For a URL that isn't https, has no host, a host that isn't
            a DNS name or IP literal, or a bad port, carries a user, password,
            query or fragment, or holds whitespace or a control character. The
            status token goes in a header, and https keeps it off the wire.
    """
    if any(c.isspace() or not c.isprintable() for c in base_url):
        raise ValueError(f"holds whitespace or a control character: {base_url[:64]!r}")
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        raise ValueError(f"must start with https://, got {base_url[:64]!r}")
    if not parts.hostname:
        raise ValueError("has no host")
    if not _HOSTNAME.fullmatch(parts.hostname):
        raise ValueError(f"has a host that isn't a DNS name or IP address: {parts.hostname[:64]!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not carry a user or password")
    if parts.query or parts.fragment:
        raise ValueError("must not carry a query or fragment")
    if parts.port == 0:
        raise ValueError("has port 0")
    port = parts.port or 443
    base = f"https://{parts.netloc}{parts.path.rstrip('/')}"
    return Endpoints(
        host=parts.hostname, port=port, healthz=f"{base}/healthz", status=f"{base}/status"
    )


def certificate_expiry(host: str, port: int, context: ssl.SSLContext | None = None) -> datetime:
    """Blocking. Handshake with host:port and read the certificate's expiry.

    The chain and the name are verified as a browser would, so a handshake
    that fails here fails for users too.

    Args:
        host: The server name, sent as SNI and checked against the certificate.
        port: The TLS port.
        context: The TLS context, or None for the system's default trust,
            which is what the checks use. Tests pass one that trusts their CA.

    Returns:
        The certificate's notAfter, in UTC.

    Raises:
        OSError: For a connection or handshake failure, ssl.SSLError included.
        ValueError: For a certificate with no readable notAfter.
    """
    context = context or ssl.create_default_context()
    with (
        socket.create_connection((host, port), timeout=TLS_TIMEOUT_S) as raw,
        context.wrap_socket(raw, server_hostname=host) as tls,
    ):
        cert = tls.getpeercert()
    not_after = cert.get("notAfter") if cert else None
    if not isinstance(not_after, str):
        raise ValueError("the certificate has no notAfter")  # noqa: TRY004  a bad value, not a caller's type
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=UTC)


def date_skew_s(header: str | None, now: datetime) -> float | None:
    """Seconds Radome's HTTP Date runs ahead of `now`, or None without a usable header."""
    if not header:
        return None
    try:
        sent = parsedate_to_datetime(header)
    except (TypeError, ValueError, OverflowError):
        # OverflowError for a zone offset like +99999999999999999.
        return None
    if sent.tzinfo is None:
        return None
    return (sent - now).total_seconds()


def failure_reason(exc: BaseException) -> str:
    """Say why a request or handshake to Radome failed.

    Looks through the exception's causes, since httpx.ConnectError wraps
    httpcore's, which wraps the socket or TLS error that says what happened.
    The Radome checks opt out of the scheduler's DNS demote, so a failed name
    lookup stays a verdict. Sentinel's own resolver reaches them through
    DNS_CHECK_ID instead.

    Args:
        exc: What the client, the deadline or the handshake raised.

    Returns:
        A short reason, such as which certificate check failed.
    """
    cur: BaseException | None = exc
    for _ in range(8):
        if cur is None:
            break
        if isinstance(cur, socket.gaierror):
            return "Radome's host name didn't resolve"
        if isinstance(cur, ssl.SSLCertVerificationError):
            # Set by the ssl module when it raises, absent on one built by hand.
            detail = str(getattr(cur, "verify_message", None) or "no detail")[:120]
            return f"its TLS certificate failed verification ({detail})"
        cur = cur.__cause__ or cur.__context__
    if isinstance(exc, TimeoutError):
        return f"no complete answer within {FETCH_DEADLINE_S:g} s"
    return humanize_error(exc)


async def fetch_bounded(
    ctx: CheckContext, url: str, max_bytes: int, headers: dict[str, str]
) -> BoundedResponse:
    """GET `url` with the whole fetch under FETCH_DEADLINE_S and the body capped.

    Args:
        ctx: The scheduler's transports.
        url: The endpoint.
        max_bytes: The most body bytes to read.
        headers: The request headers.

    Returns:
        The response, the body read, and whether it ran past `max_bytes`.

    Raises:
        TimeoutError: When the fetch, body included, runs past the deadline.
        httpx.HTTPError: For a transport failure.
        httpx.InvalidURL: For a URL httpx can't send.
    """
    async with asyncio.timeout(FETCH_DEADLINE_S):
        return await ctx.http.get_bounded(
            url, max_bytes, headers=headers, timeout=HTTP_TIMEOUT, follow_redirects=False
        )


def refusal_summary(code: int) -> str:
    """Say what a non-200 answer from /status means.

    Args:
        code: The HTTP status code.

    Returns:
        The summary line, which names the likely cause for 401, 403 and 3xx.
    """
    if code == 401:
        return "Radome refused the status token (HTTP 401)"
    if code == 403:
        # Radome's app answers 401 for any token problem and never 403.
        return "Radome's nginx refused this host's address (HTTP 403), check its /status allowlist"
    if 300 <= code < 400:
        return f"/status answered HTTP {code}, a redirect, which isn't followed with the token"
    return f"/status answered HTTP {code}"


def answer_problem(answer: BoundedResponse) -> str | None:
    """Say why a /status answer can't be parsed, or None when it can.

    Args:
        answer: The bounded response.

    Returns:
        The summary for a non-200 code, a compressed body, or a body past
        MAX_DOCUMENT_BYTES, else None.
    """
    code = answer.response.status_code
    if code != 200:
        return refusal_summary(code)
    encoding = answer.response.headers.get("content-encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        # The body is read as sent, so a compressed one can't be parsed.
        return f"/status answered with Content-Encoding {encoding[:32]!r}, not identity"
    if answer.over_limit:
        return f"the status document runs past the {MAX_DOCUMENT_BYTES} byte limit"
    return None


def _result(check: Check, t0: datetime, reading: Reading) -> CheckResult:
    """Wrap a reading in the check's envelope."""
    return CheckResult(
        check_id=check.id,
        target=check.target,
        stage=check.stage,
        status=reading.status,
        started_at=t0,
        finished_at=utcnow(),
        summary=reading.summary,
        payload=reading.payload,
        metrics=reading.metrics,
    )


class RadomeReachCheck(Check):
    """/healthz answers 200 from here, and the certificate is over 30 days from expiry."""

    id = REACH_ID
    stage = "L0"
    target = TARGET
    cadence_s = CADENCE_S
    dns_summary_demote = False

    def __init__(self, expiry: Callable[[str, int], datetime] = certificate_expiry) -> None:
        self.depends_on = [DNS_CHECK_ID]
        self._expiry = expiry

    @override
    async def run(self, ctx: CheckContext) -> CheckResult:
        """Fetch /healthz, then read the certificate's expiry.

        Args:
            ctx: The scheduler's transports.

        Returns:
            Pass, warn within TLS_DAYS_FLOOR days of expiry, fail when
            /healthz or the handshake fails, or error for a bad URL setting.
        """
        t0 = utcnow()
        return _result(self, t0, await self._read(ctx))

    async def _read(self, ctx: CheckContext) -> Reading:
        """Judge /healthz and the certificate."""
        try:
            ends = radome_endpoints(SETTINGS.radome_url)
        except ValueError as e:
            return Reading("error", f"SENTINEL_RADOME_URL {e}")
        started = time.monotonic()
        try:
            answer = await fetch_bounded(
                ctx, ends.healthz, HEALTHZ_MAX_BYTES, {"Accept-Encoding": "identity"}
            )
        except httpx.InvalidURL as e:
            return Reading("error", f"SENTINEL_RADOME_URL can't be sent: {e}")
        except (httpx.HTTPError, TimeoutError) as e:
            return Reading(
                "fail",
                f"/healthz didn't answer: {failure_reason(e)}",
                {"exception": type(e).__name__},
            )
        metrics = {"latency_ms": (time.monotonic() - started) * 1000}
        code = answer.response.status_code
        if code != 200:
            return Reading("fail", f"/healthz answered HTTP {code}", {"http": code}, metrics)
        try:
            not_after = await asyncio.wait_for(
                asyncio.to_thread(self._expiry, ends.host, ends.port), FETCH_DEADLINE_S
            )
        except (OSError, ValueError, TimeoutError) as e:
            summary = f"/healthz answered, but the TLS handshake failed: {failure_reason(e)}"
            return Reading("fail", summary, {"http": 200}, metrics)
        days = (not_after - utcnow()).total_seconds() / 86400
        metrics["days_until_expiry"] = days
        status: Status = "pass" if days > TLS_DAYS_FLOOR else "warn"
        summary = (
            f"/healthz answered in {metrics['latency_ms']:.0f} ms, certificate expires"
            f" {not_after:%Y-%m-%d} ({days:.0f} days, warn at {TLS_DAYS_FLOOR})"
        )
        return Reading(status, summary, {"http": 200, "not_after": not_after.isoformat()}, metrics)


class RadomeStatusCheck(Check):
    """/status answers with a document that keeps the contract."""

    id = STATUS_ID
    stage = "L0"
    target = TARGET
    cadence_s = CADENCE_S
    # Its summaries quote values from Radome's document.
    dns_summary_demote = False

    def __init__(self) -> None:
        self.depends_on = [REACH_ID]
        # Read by the component checks, which run in the same event loop.
        self.latest: StatusFetch | None = None
        self._seen: deque[datetime] = deque(maxlen=REPLAY_MEMORY)

    @override
    async def run(self, ctx: CheckContext) -> CheckResult:
        """Fetch and parse /status, and keep the result for the component checks.

        Args:
            ctx: The scheduler's transports.

        Returns:
            Pass; warn for a broken extra component or Radome's clock far
            ahead; fail for a failed or oversize fetch, a refused token, a
            document that breaks the contract, repeats the last one, or is old
            by Sentinel's clock; or error for a bad setting or another schema
            major.
        """
        t0 = utcnow()
        try:
            reading = await self._read(ctx)
        except BaseException:
            # The components must not go on judging the previous document.
            self.latest = StatusFetch(time.monotonic(), None, "the status check raised", 0.0)
            raise
        if reading.document is None:
            self.latest = StatusFetch(time.monotonic(), None, reading.summary, 0.0)
        else:
            lag = max(reading.metrics["document_lag_s"], 0.0)
            self.latest = StatusFetch(time.monotonic(), reading.document, "", lag)
        return _result(self, t0, reading)

    @staticmethod
    def _request() -> tuple[str, dict[str, str]] | Reading:
        """Build the /status URL and headers from the settings, or say what's wrong with them."""
        try:
            ends = radome_endpoints(SETTINGS.radome_url)
        except ValueError as e:
            return Reading("error", f"SENTINEL_RADOME_URL {e}")
        token = SETTINGS.radome_token
        if not token:
            return Reading("error", "SENTINEL_RADOME_TOKEN is not set, so /status can't be read")
        if not _BEARER_TOKEN.fullmatch(token):
            return Reading("error", "SENTINEL_RADOME_TOKEN holds characters a bearer token can't")
        return ends.status, {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            # A compressed body would be capped only after it expands.
            "Accept-Encoding": "identity",
        }

    async def _read(self, ctx: CheckContext) -> Reading:
        """Fetch /status and judge the answer."""
        request = self._request()
        if isinstance(request, Reading):
            return request
        url, headers = request
        started = time.monotonic()
        try:
            answer = await fetch_bounded(ctx, url, MAX_DOCUMENT_BYTES, headers)
        except httpx.InvalidURL as e:
            return Reading("error", f"SENTINEL_RADOME_URL can't be sent: {e}")
        except (httpx.HTTPError, TimeoutError) as e:
            return Reading(
                "fail",
                f"/status didn't answer: {failure_reason(e)}",
                {"exception": type(e).__name__},
            )
        now = utcnow()
        metrics = {"latency_ms": (time.monotonic() - started) * 1000}
        skew = date_skew_s(answer.response.headers.get("date"), now)
        if skew is not None:
            metrics["date_skew_s"] = skew
        refused = answer_problem(answer)
        if refused is not None:
            code = answer.response.status_code
            return Reading("fail", refused, {"http": code}, metrics)
        return self._judge(answer.body, metrics, now)

    def _judge(self, body: bytes, metrics: dict[str, float], now: datetime) -> Reading:
        """Parse a 200 answer and judge the document, received at `now`."""
        try:
            doc = parse_document(decode_document(body))
        except SchemaMajorError as e:
            return Reading("error", str(e), {"http": 200}, metrics)
        except StatusError as e:
            return Reading(
                "fail", f"the status document breaks the contract: {e}", {"http": 200}, metrics
            )
        payload = describe(doc)
        metrics["document_lag_s"] = (now - doc.generated_at).total_seconds()
        if is_replay(self._seen, doc):
            summary = (
                f"generated_at {doc.generated_at:%Y-%m-%d %H:%M:%S}Z repeats a recent"
                f" document's, so /status may be cached"
            )
            return Reading("fail", summary, payload, metrics)
        timing = judge_document_time(doc, now)
        if timing is not None and timing[0] == "fail":
            return Reading("fail", timing[1], payload, metrics)
        self._seen.append(doc.generated_at)
        status: Status = "warn" if doc.broken_extras or timing is not None else "pass"
        summary = status_summary(doc) if timing is None else f"{timing[1]}. {status_summary(doc)}"
        return Reading(status, summary, payload, metrics, document=doc)


class RadomeComponentCheck(Check):
    """One of Radome's components, judged from the status check's newest document."""

    stage = "L0"
    target = TARGET
    cadence_s = CADENCE_S
    # Its summary is Radome's message, which may quote OS error text.
    dns_summary_demote = False

    def __init__(self, component: str, source: RadomeStatusCheck) -> None:
        if component not in EXPECTED_COMPONENTS:
            raise ValueError(f"{component!r} is not one of Radome's expected components")
        self.id = f"layer0.radome.{component}"
        self.depends_on = [STATUS_ID]
        self._component = component
        self._source = source

    @override
    async def run(self, ctx: CheckContext) -> CheckResult:
        """Judge the component from the newest document.

        Args:
            ctx: The scheduler's transports, unused, since the status check fetched.

        Returns:
            The component's verdict, or an inconclusive skip when there is no
            document from the status check's newest run, or it is older than
            DOCUMENT_WINDOW_S.
        """
        t0 = utcnow()
        return _result(self, t0, self._judge(self._source.latest, time.monotonic()))

    def _judge(self, fetch: StatusFetch | None, now: float) -> Reading:
        """Judge the component from `fetch`, read at monotonic time `now`."""
        if fetch is None:
            return Reading(
                "skip", "the status check hasn't run yet", {"reason": "source_out_of_window"}
            )
        if fetch.document is None:
            return Reading(
                "skip",
                f"no status document to judge: {fetch.problem}",
                {"reason": "upstream_unhealthy", "suppressed_by": STATUS_ID},
            )
        held = max(now - fetch.at, 0.0)
        if held > DOCUMENT_WINDOW_S:
            summary = (
                f"the newest status document was read {held:.0f} s ago,"
                f" past {DOCUMENT_WINDOW_S:g} s"
            )
            return Reading("skip", summary, {"reason": "source_out_of_window"})
        doc = fetch.document
        component = doc.components[self._component]
        verdict, summary = judge_component(doc, component, lag_s=fetch.lag_s)
        age = measured_age_s(doc, component) + fetch.lag_s
        metrics = {**component.metrics, MEASURED_AGE_METRIC: age}
        payload: dict[str, Any] = {
            "state": component.state,
            "message": component.message,
            "checked_at": component.checked_at.isoformat(),
            "since": component.since.isoformat(),
            "interval_s": component.interval_s,
            "generated_at": doc.generated_at.isoformat(),
            "git_sha": doc.git_sha,
            "unknown_fields": list(component.unknown_fields),
        }
        return Reading(verdict, summary, payload, metrics)


def describe(doc: StatusDocument) -> dict[str, Any]:
    """Give the status check's payload, with what the document holds beyond its verdict.

    Args:
        doc: The parsed document.

    Returns:
        The payload, with lists cut to _MAX_LISTED names.
    """
    extras = doc.extra_components()[:_MAX_LISTED]
    return {
        "http": 200,
        "git_sha": doc.git_sha,
        "generated_at": doc.generated_at.isoformat(),
        "started_at": doc.started_at.isoformat(),
        "states": {n: doc.components[n].state for n in EXPECTED_COMPONENTS},
        "extra_components": {
            n: {"state": doc.components[n].state, "message": doc.components[n].message}
            for n in extras
        },
        "broken_components": dict(doc.broken_extras),
        "unknown_fields": list(doc.unknown_fields),
        "unknown_component_fields": {
            n: list(c.unknown_fields) for n, c in doc.components.items() if c.unknown_fields
        },
    }


def status_summary(doc: StatusDocument) -> str:
    """Count the expected components by state, and name the extra and broken ones.

    Args:
        doc: The parsed document.

    Returns:
        The status check's summary line.
    """
    counts: dict[str, int] = {}
    for name in EXPECTED_COMPONENTS:
        state = doc.components[name].state
        counts[state] = counts.get(state, 0) + 1
    tally = ", ".join(
        f"{counts[s]} {s}" for s in ("pass", "warn", "fail", "unknown") if s in counts
    )
    summary = (
        f"{len(EXPECTED_COMPONENTS)} components: {tally}. Git {doc.git_sha},"
        f" started {doc.started_at:%Y-%m-%d %H:%M}Z"
    )
    extras = doc.extra_components()
    if extras:
        summary += f". Extra, not alerted on: {', '.join(extras[:_MAX_LISTED])}"
    if doc.broken_extras:
        broken = "; ".join(f"{n}: {why}" for n, why in doc.broken_extras.items())
        summary += f". Extra components that break the contract: {broken}"
    return summary


if SETTINGS.radome_url:
    _status_check = RadomeStatusCheck()
    register(RadomeReachCheck())
    register(_status_check)
    for _component in EXPECTED_COMPONENTS:
        register(RadomeComponentCheck(_component, _status_check))
