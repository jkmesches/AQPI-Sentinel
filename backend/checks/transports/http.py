"""HTTP transport — thin httpx.AsyncClient wrapper.

One client per Sentinel process, shared by every check. Connection pool,
cookie jar, automatic redirect handling, and a bounded retry for
idempotent requests.
"""
from __future__ import annotations
import asyncio
import contextvars
import logging
import random
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

# === Load-bearing: separate monitoring traffic from user traffic ===
#
# One HttpClient is shared by the scheduler AND the /api/upstream map proxy, so
# a single pair of counters conflates two populations with nothing to do with
# each other. Someone scrubbing the map inflates read_timeouts with fetches
# that say nothing about whether monitoring is healthy — observed 2026-08-31,
# when the counter read 47 read timeouts while only 4 scheduled checks had
# timed out; the other 43 were map frames.
#
# That matters because read_timeouts is the signal for "upstream's latency tail
# has moved, revisit DEFAULT_TIMEOUT_S". Polluted by map usage it cannot carry
# that meaning. A contextvar attributes each request instead: the API sets it
# for the duration of a proxied request, everything else is scheduler traffic.
_CALLER: contextvars.ContextVar[str] = contextvars.ContextVar("http_caller", default="check")


def set_http_caller(kind: str):
    """Tag upstream requests made on this task. Returns the reset token."""
    return _CALLER.set(kind)


def reset_http_caller(token) -> None:
    _CALLER.reset(token)

# === Load-bearing: this timeout tracks upstream's latency, not a round number ===
#
# radarca's latency changed regime on 2026-08-16: our own latency_ms p95 went
# from ~2.4s to 5.9-8.4s and stayed there. A 25-probe sample of
# /api/radar-status/ on 2026-08-25 measured p50 3.4s, p90 17.5s, max >25s.
#
# The old 12.0s default was tuned when p95 was 2.4s. Against the new
# distribution it sits *below* upstream's p90, so a large slice of perfectly
# successful-but-slow responses were being converted into error ticks —
# ~1,500-1,800/day, rendered on the timeline as radar outages.
#
# 2026-08-31, raised 20 -> 35 on evidence the 20s ceiling could not itself
# produce. Every latency we record comes from a request that did NOT time out,
# so the distribution is censored at the ceiling and can never show a value
# above it; judging the ceiling with it is circular. layer0.origin.latency was
# added to break that — it probes the same endpoint with a 75s ceiling — and it
# measured a single sequential request at 28.2s, with over_ceiling at 2.8% of
# samples. An independent 20-round probe the same hour: p90 21.0s, max 29.9s,
# 2 of 20 past 20s. The tail genuinely crosses the old ceiling.
#
# 2026-09-14, raised 35 -> 50. over_ceiling on layer0.origin.latency — the
# measurement this comment told the next person to take — was sitting at 7.2%
# against its own "sustained above ~1% means the tail has moved" threshold.
# It had. Over 290 uncensored probes in 24h:
#
#     p50 4.8s   p75 10.9s   p90 23.0s   p95 41.9s   p99 59.4s   max 120.7s
#
# p95 was 5.9-8.4s when 35s was chosen. The 10s buckets above the old ceiling:
# 30-40s x4, 40-50s x10, 50-60s x7, 60-70s x1, 90-100s x1, 120-130s x1.
#
# This is NOT the burst case the paragraph below warns about, which is why the
# raise is justified at all: over_ceiling is 5.6% OUTSIDE episodes and 17.9%
# during them. The baseline moved, not just the peaks.
#
# 50s and no further, for the reason the 35s note already gave: the shortest
# cadence using this client is 60s, read timeouts are not retried, so worst
# case is one timeout at 83% of the cycle. 60s would consume the whole cycle
# and checks would overlap. That bound, not the latency distribution, is what
# picks this number — the tail runs to 120.7s and no reachable ceiling covers
# it. Roughly 14 of the 24 over-ceiling samples fall under 50s.
#
# What this trades away: a 45-second answer is now a slow pass rather than an
# error. That is a real upstream degradation being reclassified, not fixed, and
# the only thing still reporting it is layer0.origin.latency — which currently
# returns `pass` on samples as slow as 91.9s because its verdict keys off HTTP
# status rather than latency. If that check ever gains a latency threshold,
# this is the trade that makes it worth having.
#
# Do NOT raise it to chase burst-induced timeouts. Those come from our own
# concurrency during an episode, not from upstream being uniformly slow — a
# single request measured 0.5s during a burst that was killing five checks at
# 20s. Jitter and layer0.origin.episode address that; a longer timeout does not.
#
# Watch `over_ceiling` on layer0.origin.latency, not the censored percentiles:
#   SELECT avg(value) FROM metric_samples
#   WHERE check_id='layer0.origin.latency' AND metric='over_ceiling';
# Sustained above ~1% means the tail has moved again.
DEFAULT_TIMEOUT_S = 50.0

# One retry, not three. These are 2-minute-cadence health probes: the next
# scheduled run is itself a retry, so deep retry ladders mostly add load and
# blur the signal. A single fast retry is what converts "transient blip" into
# "no event", which measurement showed is 28% of all errors.
DEFAULT_RETRIES = 1
RETRY_BACKOFF_S = 0.5

# 5xx and 429 are retried because they are frequently transient upstream
# (qpe_1hr served 3,918 HTTP failures over 14 days yet probes clean now).
# 4xx other than 429 are NOT retried — they are deterministic answers.
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})

# === Load-bearing: a read timeout is the one failure we must NOT retry ===
#
# A ReadTimeout means the connection was established and upstream then went
# quiet past DEFAULT_TIMEOUT_S — i.e. it is alive but saturated. Retrying that
# is the worst thing we can do: we have already made it spend a full timeout
# of work, and the retry lands while it is still struggling.
#
# Measured 2026-08-31 on radarca /api/radar-status/ (112 probes, 100% HTTP
# 200 — it never fails to answer, it just answers slowly):
#   sequential          p50 5.1s  p90 13.2s  max 17.9s   0% over 20s
#   12 concurrent       p50 6.3s  p90 41.7s  max 42.2s  28% over 20s
# during a slow episode. Steady-state p90 has been 8-13s all week and rising.
# Retry counters over the same period: 9 attempted, 1 succeeded — the retry
# rescues about 1 in 9 while doubling both our wall cost per cycle
# (20s -> 40.5s, a third of a 120s cadence) and the load we add to an already
# saturated origin.
#
# ConnectTimeout / ConnectError stay retryable: those cost upstream nothing,
# and a refused or dropped SYN really is the transient blip the retry was
# introduced for. Only the "we already made them do the work" case is exempt.
NO_RETRY_EXC = (httpx.ReadTimeout,)


@dataclass(frozen=True)
class BoundedResponse:
    """A response whose body was read only up to a cap."""

    response: httpx.Response
    body: bytes
    over_limit: bool


class HttpClient:
    """Shared httpx client.

    Defaults give us a generous connection pool so that user-driven proxy
    fetches (map scrubs, timeline image previews) can't starve the
    scheduled checks. Connect timeout is shortened separately from the
    overall timeout so dead-network scenarios fail fast and free the
    connection back to the pool instead of stalling.
    """
    def __init__(self, timeout: float = DEFAULT_TIMEOUT_S):
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=5.0),
            limits=httpx.Limits(
                max_connections=200,
                max_keepalive_connections=50,
                keepalive_expiry=30.0,
            ),
            headers={"User-Agent": "Sentinel/0.1"},
            follow_redirects=True,
            http2=False,  # radarca is HTTP/1.1; avoid extra negotiation
        )
        # Cheap instrumentation for the /api/_debug/stats endpoint. If these
        # ever drift far apart from each other it means we're leaking
        # requests (e.g. an exception path didn't decrement).
        self.in_flight = 0
        self.total_requests = 0
        # Retry instrumentation: retries_attempted vs retries_succeeded tells
        # you whether the retry is earning its keep or just doubling load on a
        # genuinely-down upstream.
        self.retries_attempted = 0
        self.retries_succeeded = 0
        # Read timeouts are counted but never retried (see NO_RETRY_EXC).
        # Split by caller: only the `check` bucket is a statement about
        # upstream health, because the `proxy` bucket rises and falls with how
        # much anyone happens to be using the map. Watch check_read_timeouts
        # against check_requests — that ratio is the signal to revisit
        # DEFAULT_TIMEOUT_S; the combined ratio is not.
        self.read_timeouts = 0                      # total, both callers
        self.by_caller: dict[str, dict[str, int]] = {}

    async def _request(self, method: str, url: str, *, retries: int | None = None,
                       **kw) -> httpx.Response:
        attempts = (DEFAULT_RETRIES if retries is None else retries) + 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            self.in_flight += 1
            self.total_requests += 1
            caller = _CALLER.get()
            self.by_caller.setdefault(caller, {"requests": 0, "read_timeouts": 0})
            self.by_caller[caller]["requests"] += 1
            try:
                r = await self._client.request(method, url, **kw)
                if r.status_code in RETRY_STATUS and attempt < attempts - 1:
                    self.retries_attempted += 1
                    await self._backoff(attempt)
                    continue
                # Count a retry as successful only if the retry actually
                # produced a good answer — a final attempt that still returns
                # 500 is a failed retry, not a saved one.
                if attempt > 0 and r.status_code not in RETRY_STATUS:
                    self.retries_succeeded += 1
                    log.debug("http retry succeeded: %s %s", method, url)
                return r
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_exc = e
                if isinstance(e, NO_RETRY_EXC):
                    self.read_timeouts += 1
                    self.by_caller[caller]["read_timeouts"] += 1
                    raise
                if attempt < attempts - 1:
                    self.retries_attempted += 1
                    await self._backoff(attempt)
                    continue
                raise
            finally:
                self.in_flight -= 1
        # Only reachable if the loop exhausted on a retryable status code.
        if last_exc is not None:
            raise last_exc
        return r

    @staticmethod
    async def _backoff(attempt: int) -> None:
        # Jitter so six radar checks retrying the same URL don't resynchronize
        # into a thundering herd against an already-slow upstream.
        await asyncio.sleep(RETRY_BACKOFF_S * (attempt + 1) * (0.5 + random.random()))

    async def get(self, url: str, **kw) -> httpx.Response:
        return await self._request("GET", url, **kw)

    async def head(self, url: str, **kw) -> httpx.Response:
        return await self._request("HEAD", url, **kw)

    async def get_bounded(self, url: str, max_bytes: int, **kw: Any) -> BoundedResponse:  # noqa: ANN401  passed through to httpx
        """GET once, reading at most `max_bytes` of the raw body.

        For a peer whose answer must be small. The body streams in and the
        read stops past the cap, holding about one network chunk past it. The
        body is left as sent, never decompressed: httpx expands each
        compressed chunk whole, and one 64 KB gzip chunk can expand to 64 MB.
        A caller should ask for `Accept-Encoding: identity` and refuse a
        response whose Content-Encoding says otherwise. There is no retry:
        the caller's next run is the retry.

        Args:
            url: The URL.
            max_bytes: The most body bytes to keep. At least 1.
            **kw: Passed to httpx (headers, timeout, follow_redirects).

        Returns:
            The response with its headers, the raw body read, and whether the
            body ran past `max_bytes`, in which case `body` is cut there.

        Raises:
            ValueError: If `max_bytes` is below 1.
            httpx.HTTPError: For a transport failure or timeout.
        """
        # The exact type first: a NaN passes `< 1` and would read without a cap,
        # and a bool is an int to isinstance.
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError(f"max_bytes must be an integer of at least 1, got {max_bytes!r}")
        caller = _CALLER.get()
        counts = self.by_caller.setdefault(caller, {"requests": 0, "read_timeouts": 0})
        counts["requests"] += 1
        self.total_requests += 1
        self.in_flight += 1
        try:
            async with self._client.stream("GET", url, **kw) as response:
                body = bytearray()
                # Bounded by the cap: the loop stops once it is passed.
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > max_bytes:
                        return BoundedResponse(response, bytes(body[:max_bytes]), over_limit=True)
                return BoundedResponse(response, bytes(body), over_limit=False)
        except httpx.ReadTimeout:
            self.read_timeouts += 1
            counts["read_timeouts"] += 1
            raise
        finally:
            self.in_flight -= 1

    async def aclose(self) -> None:
        await self._client.aclose()
