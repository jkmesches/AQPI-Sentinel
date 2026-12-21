"""NOAA CO-OPS client: observed water level and tide predictions, with a disk cache.

Requests ask for meters on NAVD88, GMT, at 6-minute intervals, the same query
`backend/tools/cosmos-skill` sends. A reply that holds data, or says the station has no NAVD88
datum, is cached by station, product and date range, so a rerun of a day sends no request.
Transport errors, 429 and 5xx are retried a bounded number of times and then raised as
CoopsError, never turned into an empty series.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final

import httpx

from .scoring import MinuteSeries

log = logging.getLogger(__name__)

PRODUCTS: Final = ("water_level", "predictions")
STATION_RE: Final = re.compile(r"^\d{4,10}$")
# NOAA answers 400 with a JSON error when a station lacks a product or datum.
_ACCEPTED_STATUS: Final = (200, 400)
_RETRY_STATUS: Final = (429, 500, 502, 503, 504)
# A two-day reply is about 40 KB, and the limit holds for the cache files too.
MAX_REPLY_BYTES: Final = 5 * 1024 * 1024
Sleep = Callable[[float], Awaitable[None]]


class CoopsError(RuntimeError):
    """A CO-OPS request that failed, or a reply that is not CO-OPS JSON."""


class _RetryableError(CoopsError):
    """A failure worth another attempt: a transport error, 429, 5xx or a damaged body."""


@dataclass(frozen=True)
class CoopsConfig:
    """Where and how to ask NOAA."""

    url: str
    attempts: int
    backoff_s: float
    request_timeout_s: float
    pace_s: float
    max_abs_m: float
    application: str = "aqpi_sentinel"


@dataclass(frozen=True)
class CoopsReply:
    """One parsed reply.

    Attributes:
        station_name: NOAA's name for the station, when the reply carries one.
        series: The values by Unix minute, empty when NOAA sent none.
        error: NOAA's message when the reply is an error, else None.
        bad_rows: Rows left out for an unreadable time or a non-finite or implausible value.
    """

    station_name: str | None
    series: MinuteSeries
    error: str | None
    bad_rows: int

    @property
    def datum_missing(self) -> bool:
        """True when NOAA says the station lacks the requested datum (a lasting condition).

        Only the water-level reply's "The supported Datum values are: ..." counts. The
        predictions reply says "Please make sure the Datum input is valid" for any gap, so
        it is not taken as proof of anything.
        """
        return self.error is not None and "supported datum values" in self.error.lower()

    @property
    def cacheable(self) -> bool:
        """True for a reply worth keeping: data, or a missing datum.

        NOAA may still revise preliminary data. The first reply stands, so a day's retries all
        score against the same observations.
        """
        return self.series.minutes.size > 0 or self.datum_missing


def parse_reply(body: bytes, max_abs_m: float) -> CoopsReply:
    """Parse a CO-OPS JSON reply.

    Rows with an empty value are skipped as NOAA's gaps. Rows with a bad time, or a value that
    is not a finite number within `max_abs_m`, are skipped and counted. Where two rows share a
    minute the later one wins.

    Args:
        body: The response body.
        max_abs_m: The largest believable value in meters.

    Returns:
        The reply.

    Raises:
        CoopsError: When the body is not a JSON object, or its rows are not a list.
    """
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise CoopsError(f"reply is not JSON: {err}") from err
    if not isinstance(doc, dict):
        raise CoopsError("reply is not a JSON object")
    rows = doc.get("data") or doc.get("predictions") or []
    if not isinstance(rows, list):
        raise CoopsError("reply rows are not a list")
    values: dict[int, float] = {}
    bad = 0
    for row in rows:
        parsed = _parse_row(row, max_abs_m)
        if parsed is None:
            bad += 1
        elif parsed[1] is not None:
            values[parsed[0]] = parsed[1]
    return CoopsReply(_station_name(doc), MinuteSeries.from_mapping(values), _error_of(doc), bad)


def _parse_row(row: object, max_abs_m: float) -> tuple[int, float | None] | None:
    """Return (minute, value) for a row, a None value for an empty one, None for a bad one."""
    if not isinstance(row, dict):
        return None
    stamp, raw = row.get("t"), row.get("v")
    try:
        when = datetime.strptime(str(stamp), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
    except ValueError:
        return None
    minute = int(when.timestamp()) // 60
    if raw is None or raw == "":
        return minute, None
    value = _believable(raw, max_abs_m)
    return None if value is None else (minute, value)


def _believable(raw: object, max_abs_m: float) -> float | None:
    """Return a raw value in meters, or None unless it is a finite number within the limit."""
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):  # float(True) is 1.0
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and abs(value) <= max_abs_m else None


def _station_name(doc: dict[str, object]) -> str | None:
    meta = doc.get("metadata")
    name = meta.get("name") if isinstance(meta, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _error_of(doc: dict[str, object]) -> str | None:
    err = doc.get("error")
    if err is None:
        return None
    message = err.get("message") if isinstance(err, dict) else err
    return str(message).strip() or "NOAA reported an error"


class CoopsClient:
    """Fetch CO-OPS series through an httpx client, with a cache folder and bounded retries.

    Args:
        http: The client to send with. Its own timeouts apply per phase, and
            `config.request_timeout_s` bounds a whole request.
        cache_dir: The folder of cached replies. Created when the first reply is cached.
        config: The endpoint, retry, pacing and plausibility settings.
        sleep: Awaited between attempts and after a request, replaceable in tests.

    Raises:
        ValueError: For `attempts` below 1 or a negative time.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        cache_dir: Path,
        config: CoopsConfig,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if config.attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {config.attempts}")
        if min(config.backoff_s, config.pace_s) < 0 or config.request_timeout_s <= 0:
            raise ValueError("backoff_s and pace_s must not be negative, timeout above 0")
        self._http = http
        self._cache_dir = cache_dir
        self._config = config
        self._sleep = sleep

    async def fetch(self, station: str, product: str, begin: date, end: date) -> CoopsReply:
        """Return a station's series for a date range, from the cache when it holds one.

        Args:
            station: The CO-OPS station id, digits only.
            product: "water_level" or "predictions".
            begin: First UTC day.
            end: Last UTC day, not before `begin`.

        Returns:
            The parsed reply. An error reply from NOAA is a reply, with `error` set.

        Raises:
            ValueError: For a malformed station, an unknown product or a reversed range.
            CoopsError: When the request still fails after the attempts, or NOAA's reply
                is damaged. Nothing is cached then.
        """
        if STATION_RE.match(station) is None or product not in PRODUCTS or end < begin:
            raise ValueError(f"bad CO-OPS request: {station!r} {product!r} {begin}..{end}")
        path = self._cache_path(station, product, begin, end)
        cached = await asyncio.to_thread(self._read_cache, path)
        if cached is not None:
            return cached
        body, reply = await self._request(station, product, begin, end)
        if reply.cacheable:
            try:
                await asyncio.to_thread(_write_cache, path, body)
            except OSError as err:
                log.warning("cosmos skill: cannot cache %s: %s", path.name, err)
        await self._sleep(self._config.pace_s)
        return reply

    async def forget(self, station: str, begin: date, end: date) -> None:
        """Delete a station's cached replies for a range, so the next fetch asks NOAA again.

        Args:
            station: The CO-OPS station id.
            begin: First UTC day.
            end: Last UTC day.
        """
        for product in PRODUCTS:
            path = self._cache_path(station, product, begin, end)
            try:
                await asyncio.to_thread(path.unlink, missing_ok=True)
            except OSError as err:
                log.warning("cosmos skill: cannot delete %s: %s", path.name, err)

    def _cache_path(self, station: str, product: str, begin: date, end: date) -> Path:
        return self._cache_dir / f"{station}_{product}_{begin:%Y%m%d}_{end:%Y%m%d}.json"

    def _read_cache(self, path: Path) -> CoopsReply | None:
        """Blocking. Return the cached reply, or None when absent, damaged or oversized."""
        try:
            return parse_reply(_read_limited(path), self._config.max_abs_m)
        except FileNotFoundError:
            return None
        except (OSError, CoopsError) as err:
            log.warning("cosmos skill: ignoring unusable cache file %s: %s", path.name, err)
            return None

    async def _request(
        self, station: str, product: str, begin: date, end: date
    ) -> tuple[bytes, CoopsReply]:
        """Send the request, retrying a transient failure, and return the body and its parse."""
        params = {
            "product": product,
            "station": station,
            "begin_date": f"{begin:%Y%m%d}",
            "end_date": f"{end:%Y%m%d}",
            "datum": "NAVD",
            "units": "metric",
            "time_zone": "gmt",
            "format": "json",
            "interval": "6",
            "application": self._config.application,
        }
        last: CoopsError | None = None
        for attempt in range(self._config.attempts):
            try:
                return await self._once(station, product, params)
            except _RetryableError as err:
                last = err
                log.warning(
                    "cosmos skill: %s (attempt %d of %d)", err, attempt + 1, self._config.attempts
                )
            if attempt + 1 < self._config.attempts:
                await self._sleep(self._config.backoff_s * 2**attempt)
        raise CoopsError(f"{last} after {self._config.attempts} attempts") from last

    async def _once(
        self, station: str, product: str, params: dict[str, str]
    ) -> tuple[bytes, CoopsReply]:
        label = f"CO-OPS {station} {product}"
        try:
            async with (
                asyncio.timeout(self._config.request_timeout_s),
                self._http.stream(
                    "GET", self._config.url, params=params, headers={"Accept-Encoding": "identity"}
                ) as response,
            ):
                if response.status_code in _RETRY_STATUS:
                    raise _RetryableError(f"{label} answered HTTP {response.status_code}")
                if response.status_code not in _ACCEPTED_STATUS:
                    raise CoopsError(f"{label} answered HTTP {response.status_code}")
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise CoopsError(f"{label} sent a compressed reply")
                body = await _read_body(response)
        except (httpx.TransportError, TimeoutError) as err:
            raise _RetryableError(f"{label} failed: {type(err).__name__} {err}") from err
        if body is None:
            raise CoopsError(f"{label} sent more than {MAX_REPLY_BYTES} bytes")
        try:
            # In a thread, since a reply near the limit takes most of a second to parse.
            return body, await asyncio.to_thread(parse_reply, body, self._config.max_abs_m)
        except CoopsError as err:
            raise _RetryableError(f"{label} sent a damaged reply: {err}") from err


async def _read_body(response: httpx.Response) -> bytes | None:
    """Read a streamed body, or return None once it passes `MAX_REPLY_BYTES`.

    The body is read as sent. httpx expands a compressed chunk whole, so a reply of a few KB
    could take gigabytes before its size is seen.
    """
    body = bytearray()
    async for chunk in response.aiter_raw():
        body += chunk
        if len(body) > MAX_REPLY_BYTES:
            return None
    return bytes(body)


def _read_limited(path: Path) -> bytes:
    """Blocking. Read a cache file, raising CoopsError when it is over `MAX_REPLY_BYTES`."""
    with path.open("rb") as file:
        body = file.read(MAX_REPLY_BYTES + 1)
    if len(body) > MAX_REPLY_BYTES:
        raise CoopsError(f"larger than {MAX_REPLY_BYTES} bytes")
    return body


def _write_cache(path: Path, body: bytes) -> None:
    """Blocking. Write `body` to `path` through a temp file and a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.part")
    _ = temp.write_bytes(body)
    _ = temp.replace(path)
