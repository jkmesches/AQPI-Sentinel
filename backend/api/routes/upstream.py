"""Thin upstream proxy — fetch radarca PNGs through Sentinel so the frontend
can use them as MapLibre raster sources without CORS issues."""
from __future__ import annotations
import asyncio as _asyncio
import json
import logging as _logging
import datetime as _dt
import time as _time_mod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass as _dataclass
from pathlib import Path as _Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo as _ZoneInfo

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response

from ...archive import lookup_by_source as _archive_lookup  # noqa: TID252  file convention
from ...archive import save_image as _archive_save  # noqa: TID252  file convention
from ...checks.transports import CheckContext  # noqa: TID252  relative, as every import in this module
from ...config import (HAS_RADARCA, NEXRAD_SITES, PRODUCTS,  # noqa: TID252  file convention
                       RADAR_FOLDER, SETTINGS, image_path, is_rewritten, is_step_named,
                       manifest_rel, moment_to_prefix)
from ... import frame_images as _frames  # noqa: TID252  relative, as every import in this module
from ... import flow_percentiles as _flow  # noqa: TID252  relative, as every import in this module
from ... import fs_products as _fs
from ... import stream_files as _streams
from ...errors import humanize_error

router = APIRouter(prefix="/api/upstream")

if TYPE_CHECKING:
    import httpx


async def _radarca_get(
    ctx: CheckContext, path: str, params: dict[str, str] | None = None
) -> httpx.Response:
    """Request one path from radarca, for every route in this module.

    Args:
        ctx: The request's context, which holds the HTTP client.
        path: The path on radarca, with its leading slash.
        params: The query, if any.

    Returns:
        radarca's response, whatever its status.

    Raises:
        HTTPException: 404 where this deployment doesn't read radarca.
    """
    if not HAS_RADARCA:
        raise HTTPException(404, "not in the archive, and this deployment doesn't read radarca")
    response: httpx.Response = await ctx.http.get(f"{SETTINGS.base}{path}", params=params)
    return response


def _product_fetcher(source: str) -> Callable[[], Awaitable[_fs.FsResponse]] | None:
    """Fetcher for `_serve_source`, or None when there is no mount to read.

    Keyed on whether the tree is mounted rather than on whether radarca
    exists. AQPI publishes the same PNGs to the main archive that radarca serves, and LB1
    already reads that tree for freshness, so fetching them over HTTP put an
    origin whose p90 ran 8-13 s in front of bytes sitting on local storage.

    Tilt imagery still has no filesystem equivalent: radar-display renders it
    per elevation and nothing writes those frames to a published tree.
    """
    if not _fs.available():
        return None

    async def _fetch() -> _fs.FsResponse:
        # No semaphore: these are local reads off a mount, not connections to
        # a shared origin, so the concurrency limit the radarca path needs
        # would only add latency. The 5 s timeout inside read_image is what
        # bounds a wedged mount.
        return await _fs.read_image(source)

    return _fetch


@router.get("/product_latest.png")
async def latest_product_image(product_id: str, request: Request,
                               unit: str | None = None) -> Response:
    """Return the latest scan PNG for a product, by id. Used by MapView
    to overlay composite imagery on the map.

    Args:
        product_id: The product.
        request: The incoming request, for the app context.
        unit: One of this product's units, validated against that product's
            own vocabulary. None serves the canonical one.

    Returns:
        The newest frame.

    Raises:
        HTTPException: 404 for an unknown product or an empty manifest, 400
            for a unit this product does not publish, 502 for an upstream
            fault.
    """
    if product_id not in PRODUCTS:
        raise HTTPException(404, f"Unknown product: {product_id}")
    ctx = request.app.state.context
    try:
        details = manifest_rel(product_id, unit)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    # Step lists change at the product's own cadence (120s for the fast
    # radar composites), so re-fetching one per scrub position was pure
    # waste: this endpoint made TWO upstream calls per frame — a
    # productDetail to resolve the step plus the imageData itself — which is
    # exactly the 2.00x amplification measured on 2026-08-27.
    steps = await _product_steps_cached(ctx, product_id, details, unit)
    if not steps:
        raise HTTPException(404, "No scans available")
    latest = steps[-1]["imageName"]
    file_path = image_path(product_id, latest, unit)
    try:
        body, ct, prov = await _serve_source(
            request.app, ctx, file_path, fetcher=_product_fetcher(file_path),
            cache_key=_frame_key(product_id, file_path, steps, -1))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Upstream image fetch failed: {humanize_error(e)}")
    return Response(
        content=body,
        media_type="image/png",
        headers={"cache-control": "no-store", "x-scan-name": latest},
    )


@router.get("/product_steps")
async def product_steps(product_id: str, request: Request,
                        unit: str | None = None) -> dict[str, object]:
    """Return the time-step manifest for a product so the frontend can drive
    play/step controls on the map. {n, current_idx, steps:[{i,ts,imageName,frame}]}.

    `frame` identifies a step's picture. It changes when a new forecast run
    replaces the picture, even where the file name and the time stay the same,
    so the map can keep a frame for as long as its `frame` is listed.

    Wraps the upstream call so transport errors surface as a clean 502 to the
    client instead of a 500 with an httpx traceback — the frontend retries
    on 5xx and a bare 500 is indistinguishable from a code bug in the logs.

    Args:
        product_id: The product.
        request: The incoming request, for the app context.
        unit: One of this product's units, or None for the canonical one.

    Returns:
        The step list, with its length and the newest index.

    Raises:
        HTTPException: 404 for an unknown product, 400 for a unit this
            product does not publish, 502 for an upstream fault.
    """
    if product_id not in PRODUCTS:
        raise HTTPException(404, f"unknown product: {product_id}")
    ctx = request.app.state.context
    # Validated against this product's own vocabulary rather than a global
    # list, since the vocabularies differ: rainfall is in or mm and the
    # rates are in/h or mm/h.
    try:
        details = manifest_rel(product_id, unit)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    raw = await _product_steps_cached(ctx, product_id, details, unit)
    out = [
        {"i": i, "ts": s.get("timestamp"), "imageName": s.get("imageName"),
         "day": s.get("day"), "date": s.get("date"), "time": s.get("time"),
         "frame": _frame_id(product_id, raw, i)}
        for i, s in enumerate(raw)
    ]
    return {"product_id": product_id, "n": len(out), "current_idx": len(out) - 1, "steps": out}


@router.get("/product_image.png")
async def product_image_by_step(product_id: str, step: int, request: Request,
                                unit: str | None = None,
                                ts: str | None = None,
                                frame: str | None = None) -> Response:
    """Return the picture for one step (0-indexed; negative wraps from end).

    A browser that reads WebP gets the lossless WebP copy once there is one,
    which holds the same pixels in fewer bytes.

    Args:
        product_id: The product.
        step: Which step, negative counting from the newest.
        request: The incoming request, for the app context.
        unit: One of this product's units, or None for the canonical one.
        ts: The step's time as /product_steps gave it. The window moves while
            a page holds its list, so the step with this time is served even
            when `step` now points at another.
        frame: The step's `frame` from /product_steps. It comes before the time,
            because a manifest can list two pictures for one time. Once a new
            run has replaced that picture, the time finds the run's own.

    Returns:
        The frame.

    Raises:
        HTTPException: 404 for an unknown product, an empty manifest or a
            time no longer listed, 400 for a step out of range or a unit this
            product does not publish, 502 for an upstream fault.
    """
    _PROXY_HITS["product_image"] += 1
    if product_id not in PRODUCTS:
        raise HTTPException(404, f"Unknown product: {product_id}")
    ctx = request.app.state.context
    try:
        details = manifest_rel(product_id, unit)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    # Was an inline productDetail call, duplicating _product_steps_cached and
    # costing a second upstream hit per scrubbed frame. Going through the cache
    # removes that AND is what lets this route read a filesystem manifest on a
    # profile with no HTTP origin — the inline fetch could only ever talk to
    # radarca.
    steps = await _product_steps_cached(ctx, product_id, details, unit)
    if not steps:
        raise HTTPException(404, "No scans available")
    named = _step_of_frame(product_id, steps, frame)
    step = _step_index(steps, step, ts) if named is None else named
    name = steps[step]["imageName"]
    file_path = image_path(product_id, name, unit)
    _fetch = _product_fetcher(file_path)
    frame_key = _frame_key(product_id, file_path, steps, step)
    headers = {
        # Short, because the same URL can name a newer forecast run's picture.
        # The map keeps its own copy of each frame under the frame's identity.
        "cache-control": "public, max-age=30",
        "vary": "Accept",
        "x-scan-name": name,
        "x-scan-ts": steps[step].get("timestamp") or "",
        "x-step": str(step),
        "x-total": str(len(steps)),
    }

    wants_webp = "image/webp" in request.headers.get("accept", "")
    small = _WEBP_CACHE.get(frame_key or file_path) if wants_webp else None
    if small is not None:
        return Response(
            content=small, media_type="image/webp", headers={**headers, "x-sentinel-cache": "lru"}
        )

    # LRU -> local archive -> upstream. Scrubbing over frames Sentinel has
    # already captured now costs radarca nothing at all. A forecast frame
    # skips the archive, which only knows the file name.
    try:
        body, ct, prov = await _serve_source(
            request.app, ctx, file_path, fetcher=_fetch, cache_key=frame_key
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Upstream image fetch failed: {humanize_error(e)}") from e

    if wants_webp:
        _ = _queue_webp(frame_key or file_path, body)
    return Response(
        content=body, media_type=ct or "image/png", headers={**headers, "x-sentinel-cache": prov}
    )


def _step_of_frame(product_id: str, steps: list[dict[str, Any]], frame: str | None) -> int | None:
    """Find the step whose picture /product_steps named `frame`, or None when it isn't listed."""
    if not frame:
        return None
    return next((i for i in range(len(steps)) if _frame_id(product_id, steps, i) == frame), None)


def _step_index(steps: list[dict[str, Any]], step: int, ts: str | None) -> int:
    """Find the step a request means in the manifest as it is now.

    Args:
        steps: The manifest's steps, not empty.
        step: The index asked for, negative counting from the newest.
        ts: The time asked for, or None to go by the index alone.

    Returns:
        The index of the step.

    Raises:
        HTTPException: 400 for an index out of range with no time to go by,
            404 for a time the manifest no longer lists.
    """
    at = step + len(steps) if step < 0 else step
    in_range = 0 <= at < len(steps)
    if ts is None:
        if not in_range:
            raise HTTPException(400, f"Step out of range (0..{len(steps) - 1})")
        return at
    if in_range and steps[at].get("timestamp") == ts:
        return at
    for i, s in enumerate(steps):
        if s.get("timestamp") == ts:
            return i
    raise HTTPException(404, f"no step at {ts}")


def _frame_run(product_id: str, steps: list[dict[str, Any]], index: int) -> str | None:
    """Return what tells one run's frame from another's, when the name does not.

    Most products put the frame's time in its file name and write it once, so
    the name alone identifies the bytes. Two kinds reuse their names. A
    `step_named` product (the HRRR forecasts) is told apart by the step's valid
    time, which moves with each run. A `rewritten` product (the nowcast and
    CoSMoS) keeps the valid time too, so it takes the time the manifest was
    written, once per run. The manifest comes after the run's frames (measured
    on the published tree, 2026-11-25 and 2027-01-01), so it never names bytes
    from an older run. radarca doesn't give that time, and there the time the
    window starts has to do.

    Args:
        product_id: The product.
        steps: The manifest's steps.
        index: The step the frame came from.

    Returns:
        The time that identifies the run, or None when the name is enough.

    Raises:
        HTTPException: 502 when that time is missing, since the name alone
            would serve an old run's frame.
    """
    step = steps[index]
    if is_step_named(product_id):
        run = step.get("timestamp")
    elif is_rewritten(product_id):
        # A step without a time sorts first, so the window starts at the first one with a time.
        starts = (s["timestamp"] for s in steps if s.get("timestamp"))
        run = step.get(_fs.WRITTEN) or next(starts, None)
    else:
        return None
    if not run:
        raise HTTPException(
            502,
            f"{product_id} step {step.get('imageName')!r} has no timestamp, "
            "and its file name alone does not identify the frame",
        )
    return str(run)


def _frame_key(product_id: str, source: str, steps: list[dict[str, Any]], index: int) -> str | None:
    """The memory-cache key for one manifest step's frame, when its name is not enough.

    Args:
        product_id: The product.
        source: The frame's path, from image_path.
        steps: The manifest's steps.
        index: The step the frame came from.

    Returns:
        "<source>@<time>" for a product whose names are reused, else None,
        which keeps the plain name as the key and the archive in front of
        upstream.

    Raises:
        HTTPException: 502 when the time that tells the runs apart is missing.
    """
    run = _frame_run(product_id, steps, index)
    return None if run is None else f"{source}@{run}"


def _frame_id(product_id: str, steps: list[dict[str, Any]], index: int) -> str | None:
    """Return the identity /product_steps gives one step's picture.

    Args:
        product_id: The product.
        steps: The manifest's steps.
        index: The step.

    Returns:
        The file name, with the run's time where the name is reused, or None
        when the step doesn't say enough to identify its picture.
    """
    try:
        run = _frame_run(product_id, steps, index)
    except HTTPException:
        return None
    name = steps[index].get("imageName")
    return name if run is None or name is None else f"{name}@{run}"


_MB = 1_000_000

# Frames by key, in memory, so a frame already read is not read again. The
# composites run to about 1 MB each, so a bound on the count would say little
# about the memory used.
_IMAGE_CACHE: _frames.SizedLru[tuple[bytes, str]] = _frames.SizedLru(256 * _MB)
# The same frames as lossless WebP, under the same keys.
_WEBP_CACHE: _frames.SizedLru[bytes] = _frames.SizedLru(256 * _MB)
# Frames being encoded, and the most that may wait. A burst past it is served
# as PNG and encoded on a later request.
_WEBP_TASKS: dict[str, _asyncio.Task[None]] = {}
_WEBP_MAX_WAITING = 64
# Frames that gain nothing as WebP, so they are not encoded at each request.
_WEBP_SKIP: _frames.SizedLru[bool] = _frames.SizedLru(10_000)


async def _encode_frame(key: str, body: bytes) -> None:
    """Encode one frame and keep the copy, or note that there is no gain."""
    small = await _frames.encode_webp_async(body)
    if small is None:
        _WEBP_SKIP.put(key, True)
    else:
        _WEBP_CACHE.put(key, small, len(small))


def _queue_webp(key: str, body: bytes) -> _asyncio.Task[None] | None:
    """Encode a frame in the background, unless that is done, underway or not worth it.

    Args:
        key: The frame's cache key.
        body: Its PNG bytes.

    Returns:
        The task encoding it, or None when nothing needs encoding.
    """
    running = _WEBP_TASKS.get(key)
    if running is not None:
        return running
    if (
        len(body) < _frames.WEBP_MIN_BYTES
        or key in _WEBP_CACHE
        or key in _WEBP_SKIP
        or len(_WEBP_TASKS) >= _WEBP_MAX_WAITING
    ):
        return None
    task = _asyncio.create_task(_encode_frame(key, body))
    _WEBP_TASKS[key] = task

    def _done(t: _asyncio.Task[None]) -> None:
        _ = _WEBP_TASKS.pop(key, None)
        if not t.cancelled() and t.exception() is not None:
            _log.warning("could not encode %s as WebP: %r", key, t.exception())

    task.add_done_callback(_done)
    return task


# === Load-bearing: single-flight, negative cache, and a concurrency cap ===
#
# Measured 2026-08-27: one map scrub produced 347 upstream imageData calls for
# only 182 distinct URLs. Individual frames were fetched 7-11 times, and the
# water_depth image that 404s upstream was re-requested 11 times in one pass.
#
# Cause: there is an `await` between the LRU check and the LRU write, so N
# concurrent requests for the same frame all miss the cache and all hit
# upstream (a thundering herd on our own proxy). A non-200 cached nothing at
# all, so a known-missing image was re-fetched on every single request.
#
# This matters more than ordinary inefficiency: radarca is slow and fragile —
# measured p50 3.4s / p90 8.3s while completely idle — and it is someone
# else's production research system. Our dashboard should not be capable of
# multiplying one operator's scrub into a burst against it.
#
# _INFLIGHT      collapses concurrent identical fetches into one.
# _NEG_CACHE     remembers a non-200 briefly so we stop hammering a 404.
# _UPSTREAM_SEM  caps how many user-driven image fetches can be in flight at
#                once, independent of the scheduled checks' own traffic.
_INFLIGHT: dict[str, "_asyncio.Task[tuple[bytes, str]]"] = {}
_NEG_CACHE: dict[str, float] = {}
_NEG_TTL_S = 120.0
# The same for a file on the mount. It can be refused because it is half
# written, and asking again costs a read of milliseconds.
_NEG_MOUNT_TTL_S = 5.0
_NEG_MAX = 1_000
_UPSTREAM_SEM = _asyncio.Semaphore(6)

# Short-TTL memo of productDetail step lists. The fast composites publish
# every 120s, so a few seconds of staleness is invisible to a scrubbing
# operator while collapsing a whole scrub's worth of lookups into one call.
# Inbound image-proxy request counter, surfaced in /api/_debug/stats. The
# browser-side request count can't distinguish a network fetch from an HTTP
# cache hit, so this is the only honest way to see what the map actually
# costs the backend.
_PROXY_HITS: dict[str, int] = {"product_image": 0, "xband_scan": 0,
                               "image_by_source": 0, "tilt_image": 0}

_PD_TTL_S = 90.0
# The same off the mount, where a read costs milliseconds.
_PD_MOUNT_TTL_S = 15.0
_PD_CACHE: dict[str, tuple[float, list]] = {}
_PD_REFRESHING: set[str] = set()


# === Load-bearing: stale-while-revalidate, not plain TTL ===
#
# These listings say WHICH frames exist; the images themselves come from our
# LRU/archive in milliseconds. With a plain 20s TTL, selecting a radar more
# than 20s after the last request blocked on radarca — measured 6.2s for one
# selection whose image was already in the LRU. radarca's p50 is 3.4s and p90
# 8.3s, so a user interaction must never wait on it.
#
# Fresh window: serve immediately. Stale but present: serve the stale list AND
# refresh in the background — radars publish every ~120s, so a listing a
# minute old still names the frames that exist. Only a completely cold entry
# blocks, and the scheduled L2 checks touch every radar every 120s, so that is
# rare after boot.
_XB_TTL_S = 90.0
_XB_CACHE: dict[tuple[str, str], tuple[float, list]] = {}
_XB_REFRESHING: set[tuple[str, str]] = set()
# Strong references to the in-flight refresh tasks. See _spawn_xband_refresh.
_XB_TASKS: set[_asyncio.Task[None]] = set()


async def _xband_fetch_listing(ctx, folder: str, prefix: str) -> list:
    r = await _radarca_get(
        ctx, "/api/xbandRadarImages/", {"radarFolder": folder, "productPrefix": prefix}
    )
    if r.status_code != 200:
        raise HTTPException(502, f"upstream xbandRadarImages HTTP {r.status_code}")
    return r.json().get("images") or []


def _spawn_xband_refresh(ctx: CheckContext, folder: str, prefix: str,
                         pool: object = None) -> None:
    """Start one background listing refresh and keep a reference to it.

    asyncio holds only a weak reference to a bare task, so a fire-and-forget
    refresh can be collected before it runs. The key is added to
    _XB_REFRESHING here and removed in the task's `finally`, so a task that
    never runs leaves the key set and no further refresh is scheduled for
    that radar, freezing its listing for the life of the process.

    Args:
        ctx: Request context carrying the HTTP client.
        folder: The radar's upstream folder name.
        prefix: The product prefix to list.
        pool: Database pool for the archive fallback, or None to skip it.
    """
    key = (folder, prefix)
    _XB_REFRESHING.add(key)
    task = _asyncio.create_task(_xband_refresh_bg(ctx, folder, prefix, pool))
    _XB_TASKS.add(task)
    task.add_done_callback(_XB_TASKS.discard)


async def _xband_refresh_bg(ctx: CheckContext, folder: str, prefix: str,
                            pool: object = None) -> None:
    """Replace one radar's cached frame listing, preferring upstream.

    Falls back to the local archive when the upstream listing fails, which is
    what keeps the listing moving on a deployment with no display tier to ask
    and during any outage of one. The archive gains a frame per radar every
    120 s from L4, so it is a live source rather than a last resort; without
    this the cached listing could only age, however current the data under it
    was, until the process restarted.

    Args:
        ctx: Request context carrying the HTTP client.
        folder: The radar's upstream folder name.
        prefix: The product prefix to list.
        pool: Database pool for the archive fallback, or None to skip it.
    """
    key = (folder, prefix)
    try:
        imgs = await _xband_fetch_listing(ctx, folder, prefix)
        _XB_CACHE[key] = (_time_mod.monotonic() + _XB_TTL_S, imgs)
    except Exception:  # noqa: BLE001  any upstream failure means fall back
        # Hold the TTL either way, so upstream is retried rather than hammered
        # once it comes back.
        local = await _xband_listing_local(pool, folder, prefix)
        if local:
            _XB_CACHE[key] = (_time_mod.monotonic() + _XB_TTL_S, local)
    finally:
        _XB_REFRESHING.discard(key)


async def _xband_listing_local(pool, folder: str, prefix: str) -> list:
    """Reconstruct a radar's recent frame list from our own archive.

    We already hold 95-100% of every radar's rolling window — measured
    2026-08-28: XSCR 23/23, XSCV 26/27, XSCW 25/26, XSWR 25/26, CBAND 13/17 —
    because the L4 check archives each radar's newest frame every 120s. So
    the listing is answerable locally, and answering it locally means the map
    keeps working even when radarca does not.

    What we are always missing is the NEWEST frame or two: L4 archives one
    cycle behind, so the live edge lags by up to a check interval. That is
    why this is the floor rather than the whole story — a background refresh
    still pulls upstream to discover frames newer than ours.
    """
    if pool is None:
        return []
    rows = await pool.fetch(
        """
        SELECT source FROM image_index
        WHERE source LIKE $1 AND source LIKE $2
        ORDER BY source DESC
        LIMIT 40
        """,
        # `_` is LIKE's single-char wildcard, which conveniently matches the
        # literal underscore in `<folder>_<prefix>_<timestamp>.png` — so the
        # pattern needs no ESCAPE clause.
        f"xband_chivo/{folder}/%", f"%_{prefix}_%",
    )
    # filenames embed the timestamp, so lexical order IS chronological
    return [r["source"] for r in reversed(rows)]


async def _xband_listing_cached(ctx, folder: str, prefix: str, pool=None) -> list:
    key = (folder, prefix)
    now = _time_mod.monotonic()
    hit = _XB_CACHE.get(key)
    if hit is not None:
        if hit[0] <= now and key not in _XB_REFRESHING:
            _spawn_xband_refresh(ctx, folder, prefix, pool)
        return hit[1]                       # fresh or stale, answer now

    # Cold. Prefer our own archive over blocking on a 3-8s upstream call —
    # this is the last path that could still make a click wait on radarca.
    local = await _xband_listing_local(pool, folder, prefix)
    if local:
        _XB_CACHE[key] = (now, local)       # already stale: refresh right away
        if key not in _XB_REFRESHING:
            _spawn_xband_refresh(ctx, folder, prefix, pool)
        return local

    imgs = await _xband_fetch_listing(ctx, folder, prefix)
    _XB_CACHE[key] = (now + _XB_TTL_S, imgs)
    return imgs


async def _pd_fetch(ctx, details_path: str, product_id: str | None = None) -> list:
    # Read the manifest the publisher wrote rather than radarca's rendering
    # of it: the same document, one hop earlier. Keyed on the mount so a
    # deployment without one (the test deployment) keeps calling
    # productDetail. See backend/fs_products.
    if _fs.available():
        if product_id is None:
            raise HTTPException(500, "filesystem manifest needs a product id")
        try:
            return await _fs.read_steps(product_id)
        except _asyncio.TimeoutError:
            raise HTTPException(
                504, f"backend read timed out after {_fs.FS_TIMEOUT_S:g}s "
                     f"— mount may be hung")
        except FileNotFoundError:
            raise HTTPException(404, f"no manifest published for {product_id}")
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, TypeError) as e:
            # Caught mid-rewrite by the publisher. A retry succeeds, so this
            # is a transient read fault rather than a missing product. The
            # last two are valid JSON that isn't an object with steps.
            raise HTTPException(502, f"manifest is not a list of steps: {e}") from e
        except OSError as e:
            raise HTTPException(502, f"backend read failed: {humanize_error(e)}")
    try:
        pd = await _radarca_get(ctx, "/api/productDetail", {"file": details_path})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Upstream unavailable: {humanize_error(e)}")
    if pd.status_code != 200:
        raise HTTPException(502, f"Upstream returned HTTP {pd.status_code}")
    return pd.json().get("steps") or []


# Strong references to the in-flight manifest refreshes. See the comment at
# the create_task below.
_PD_TASKS: set[_asyncio.Task[None]] = set()


def _pd_key(product_id: str, unit: str | None) -> str:
    """The manifest cache key.

    Carries the unit, because one product publishes a manifest per unit and
    they list different frames at different times. Keyed on the product
    alone, a switch to millimeters would be served whatever the inches
    manifest had cached, and the frames would be the wrong ones without
    anything saying so.

    Args:
        product_id: The product.
        unit: The unit label, or None for the canonical one.

    Returns:
        The key.
    """
    return product_id if unit is None else f"{product_id}\x00{unit}"


async def _pd_refresh_bg(ctx: CheckContext, product_id: str,
                         details_path: str,
                         unit: str | None = None) -> None:
    key = _pd_key(product_id, unit)
    try:
        _PD_CACHE[key] = (_time_mod.monotonic() + _PD_TTL_S,
                          await _pd_fetch(ctx, details_path, product_id))
    except Exception:
        pass
    finally:
        _PD_REFRESHING.discard(key)


# How long a request waits for a newer list while it has an old one to serve. A
# read takes milliseconds, so a longer one means that the mount hangs.
_PD_PATIENCE_S = 0.5
# The list reads underway on the mount, so that requests share them.
_PD_READS: dict[str, _asyncio.Task[list]] = {}


async def _pd_read_mount(ctx: CheckContext, key: str, details_path: str, product_id: str) -> list:
    """Read a list off the mount and keep it, or keep the old one for as long if that fails."""
    hit = _PD_CACHE.get(key)
    try:
        steps = await _pd_fetch(ctx, details_path, product_id)
    except HTTPException:
        if hit is None:
            raise
        steps = hit[1]
    _PD_CACHE[key] = (_time_mod.monotonic() + _PD_MOUNT_TTL_S, steps)
    return steps


async def _pd_from_mount(ctx: CheckContext, key: str, details_path: str, product_id: str) -> list:
    """Return a list off the mount, from memory while it is recent or the mount hangs."""
    hit = _PD_CACHE.get(key)
    if hit is not None and hit[0] > _time_mod.monotonic():
        return hit[1]
    task = _PD_READS.get(key)
    if task is None:
        task = _asyncio.create_task(_pd_read_mount(ctx, key, details_path, product_id))
        _PD_READS[key] = task

        def _forget(done: _asyncio.Task[list]) -> None:
            _ = _PD_READS.pop(key, None)
            # Marks a failure as seen, for when each waiter has left.
            _ = done.cancelled() or done.exception()

        task.add_done_callback(_forget)
    if hit is not None:
        finished, _ = await _asyncio.wait({task}, timeout=_PD_PATIENCE_S)
        if not finished:
            return hit[1]
    return await _asyncio.shield(task)


async def _product_steps_cached(ctx: CheckContext, product_id: str,
                                details_path: str,
                                unit: str | None = None) -> list:
    """Return a product's steps, from memory while they are recent enough.

    From radarca an old list is served while a new one loads, for the same
    reason as _xband_listing_cached: switching composite must not block on a
    3-8 s upstream call. From the mount the read takes milliseconds, and a list
    nobody had asked for in an hour would name frames that are gone, so the
    old list is served only when the read fails or takes over _PD_PATIENCE_S.

    Raises:
        HTTPException: When there is no list to fall back on and the read
            fails, as _pd_fetch says.
    """
    now = _time_mod.monotonic()
    key = _pd_key(product_id, unit)
    if _fs.available():
        return await _pd_from_mount(ctx, key, details_path, product_id)
    hit = _PD_CACHE.get(key)
    if hit is not None:
        if hit[0] <= now and key not in _PD_REFRESHING:
            _PD_REFRESHING.add(key)
            # Held, because asyncio keeps only a weak reference and a
            # refresh collected mid-flight leaves the key in
            # _PD_REFRESHING forever, so that manifest never refreshes
            # again for the life of the process.
            task = _asyncio.create_task(
                _pd_refresh_bg(ctx, product_id, details_path, unit))
            _PD_TASKS.add(task)
            task.add_done_callback(_PD_TASKS.discard)
        return hit[1]
    steps = await _pd_fetch(ctx, details_path, product_id)
    _PD_CACHE[key] = (now + _PD_TTL_S, steps)
    return steps


@router.get("/image_by_source.png")
async def image_by_source(source: str, request: Request):
    """Serve the captured image for an L4 source path.

    Lookup order:
      1. In-memory LRU cache (this process).
      2. Local archive (data/archive + image_index → sha256).
      3. Upstream radarca (last-resort, populates archive on success), where
         this deployment reads it. Otherwise 404.

    Returns 502 only if the upstream rotated the file out AND we don't
    have it archived locally."""
    _PROXY_HITS["image_by_source"] += 1
    # Without radarca there is nothing to fetch. A fetch that only fails would
    # also be shared with the map's own request for the same frame.
    body, ct, prov = await _serve_source(
        request.app, request.app.state.context, source, archive_only=not HAS_RADARCA
    )
    return Response(
        content=body, media_type=ct,
        headers={"cache-control": "public, max-age=300", "x-sentinel-cache": prov},
    )


async def _serve_source(app, ctx, source: str, fetcher=None,
                        origin_url: str | None = None, *,
                        archive_only: bool = False,
                        cache_key: str | None = None) -> tuple[bytes, str, str]:
    """Resolve one upstream image path to bytes, cheapest source first.

    Order: in-process LRU -> local archive -> upstream. With `cache_key` (from
    _frame_key, for a frame whose file name is reused every run) the LRU, the
    single-flight and the negative cache use that key, and the archive is
    skipped, since it finds frames by file name alone.

    The archive step is the important one and was missing from the map's two
    hot paths (product_image.png, xband_scan.png) — they went straight
    upstream every time despite Sentinel already holding 63k composite frames
    and 152k radar frames locally, back to 2026-05-16. Anything we have ever
    captured is served from our own copy; upstream is only touched for frames
    we have genuinely never seen.

    Returns (body, content_type, provenance) where provenance is one of
    lru | disk | mount | upstream, surfaced as the x-sentinel-cache header.
    A frame that cost radarca something therefore says so in devtools.
    """
    if archive_only and cache_key is not None:
        raise ValueError(f"{source}: archive_only needs a frame the archive can name")
    key = cache_key or source
    cached = _IMAGE_CACHE.get(key)
    if cached is not None:
        body, ct = cached
        return body, ct, "lru"

    store = getattr(app.state, "store", None)
    pool = store.pool if store else None
    if pool is not None and SETTINGS.archive_enabled and cache_key is None:
        hit = await _archive_lookup(pool, SETTINGS.archive_root, source)
        if hit is not None:
            body, ct = hit
            _IMAGE_CACHE.put(key, (body, ct), len(body))
            return body, ct, "disk"

    # A frame that has aged out of the origin's rolling window exists only in
    # our archive; there is no URL left to fetch it from. Say so rather than
    # asking upstream for something it cannot have.
    if archive_only:
        raise HTTPException(404, f"{source} is not in the archive")

    exp = _NEG_CACHE.get(key)
    if exp is not None:
        if exp > _time_mod.monotonic():
            raise HTTPException(
                502, f"upstream image unavailable for {source} (negative-cached)"
            )
        _NEG_CACHE.pop(key, None)

    task = _INFLIGHT.get(key)
    if task is None:
        task = _asyncio.create_task(
            _fetch_image_upstream(ctx, pool, source, fetcher, origin_url, cache_key=key))
        _INFLIGHT[key] = task

        def _forget(_t: _asyncio.Task[tuple[bytes, str]]) -> None:
            _ = _INFLIGHT.pop(key, None)

        task.add_done_callback(_forget)
    body, ct = await _asyncio.shield(task)
    # Name the origin the bytes came from rather than the tier's position.
    # "upstream" meant radarca when this was written and now usually means a
    # local read, which made x-sentinel-cache misleading in devtools at the
    # moment it became the most useful thing in that header.
    #
    # A fetcher alone no longer means the mount. The tilt routes pass one for
    # radar-display over HTTP too, and did from the start, so every tilt frame
    # has been labeled "mount" while crossing the network. What separates
    # them is origin_url: a caller reading a file names no origin.
    if fetcher is None:
        prov = "upstream"          # radarca's imageData
    else:
        prov = "upstream" if origin_url else "mount"
    return body, ct, prov


def _note_missing(key: str, ttl_s: float) -> None:
    """Remember that a frame can't be had, and forget the notes that ran out."""
    now = _time_mod.monotonic()
    if len(_NEG_CACHE) >= _NEG_MAX:
        for old in [k for k, until in _NEG_CACHE.items() if until <= now]:
            del _NEG_CACHE[old]
    _NEG_CACHE[key] = now + ttl_s


async def _fetch_image_upstream(ctx, pool, source: str, fetcher=None,
                                origin_url: str | None = None,
                                cache_key: str | None = None) -> tuple[bytes, str]:
    """Fetch one image, populate caches, archive it.

    `cache_key` replaces `source` as the LRU and negative-cache key, as in
    _serve_source. Such a frame isn't archived here: each run would add its
    whole window under the same names, and the checks archive the newest one.

    ``fetcher`` lets a second origin reuse every protection built around this
    path — the LRU, the single-flight, the negative cache and the archive are
    all keyed on the LOGICAL source string, so they do not care where the
    bytes came from. Default (None) is radarca's imageData, under
    _UPSTREAM_SEM so a scrub can't open an unbounded number of concurrent
    connections against a slow origin. Callers supplying a fetcher are
    responsible for their own origin's concurrency cap, because the right
    limit differs per upstream.
    """
    if fetcher is None:
        async with _UPSTREAM_SEM:
            ir = await _radarca_get(ctx, "/api/imageData", {"file": source})
        origin_url = f"{SETTINGS.base}/api/imageData?file={source}"
    else:
        ir = await fetcher()
    key = cache_key or source
    if ir.status_code != 200 or not ir.headers.get("content-type", "").startswith("image/"):
        from_mount = fetcher is not None and origin_url is None
        _note_missing(key, _NEG_MOUNT_TTL_S if from_mount else _NEG_TTL_S)
        raise HTTPException(502, f"upstream image HTTP {ir.status_code} for {source}")
    body = ir.content
    ct = ir.headers.get("content-type", "image/png")
    _IMAGE_CACHE.put(key, (body, ct), len(body))
    # Opportunistically archive — same logic as a live L4 capture, so a
    # source we proxy-fetched for the first time gets a long-term home.
    if pool is not None and SETTINGS.archive_enabled and key == source:
        _asyncio.create_task(
            _archive_save(
                pool, SETTINGS.archive_root,
                source=source, content=body, content_type=ct,
                marker=SETTINGS.storage_marker, origin_url=origin_url,
            )
        )
    return body, ct


_XBAND_TS_RE = __import__("re").compile(r"_(\d{8})-(\d{4})\.png$")

# Painted share of each frame, 0 to 1, by the key its picture is cached under.
_activity_cache: _frames.SizedLru[float] = _frames.SizedLru(20_000)
# How many frames one activity request reads and measures at a time. Off the
# mount it is one, since radarca is slow and shared with others.
_ACTIVITY_WIDTH = 4


async def _activity_for(app: FastAPI, ctx: CheckContext, scan_path: str,
                        fetcher: Callable[[], Awaitable[_fs.FsResponse]] | None = None,
                        cache_key: str | None = None) -> float:
    """Non-empty pixel fraction for one frame.

    Goes through _serve_source, so the sparkline is computed from our own
    archived copy wherever we have one. This endpoint is the single largest
    consumer of upstream bandwidth in the whole app — selecting a composite
    asks it for EVERY step in the timeline (31 frames), and before this it
    fetched all of them straight from radarca and decoded each with PIL.

    `fetcher` reads the frame off the mount where there is one, as the map's
    own request does. The two share one fetch per frame, so a slower source
    here would hold up the map. `cache_key` is _frame_key's, for a frame whose
    name is reused, and keys this cache as it keys _serve_source's.

    The decode runs in a thread. On the event loop, 31 composites held up
    everything else the server had to answer.
    """
    key = cache_key or scan_path
    cached = _activity_cache.get(key)
    if cached is not None:
        return cached
    try:
        body, _ct, _prov = await _serve_source(app, ctx, scan_path, fetcher=fetcher,
                                               cache_key=cache_key)
    except Exception:
        # Not cached, since the frame may be readable a moment later.
        return 0.0
    ratio = await _asyncio.to_thread(_frames.painted_share, body)
    _activity_cache.put(key, ratio)
    return ratio


async def warm_frame(key: str, body: bytes) -> None:
    """Measure and encode one frame before the map asks for it.

    Args:
        key: The key the frame is cached under, from _frame_key or its path.
        body: Its PNG bytes.
    """
    if key not in _activity_cache:
        ratio = await _asyncio.to_thread(_frames.painted_share, body)
        _activity_cache.put(key, ratio)
    encoding = _queue_webp(key, body)
    if encoding is not None:
        await _asyncio.shield(encoding)
    elif key not in _WEBP_CACHE:
        # Not worth encoding, so the PNG is what gets served.
        _IMAGE_CACHE.put(key, (body, "image/png"), len(body))


async def published_frames(ctx: CheckContext, product_id: str) -> list[tuple[str, str]]:
    """List a product's frames as its manifest names them now.

    Args:
        ctx: The app's check context.
        product_id: The product.

    Returns:
        (path, cache key) pairs, oldest first.

    Raises:
        HTTPException: When the manifest cannot be read, or a frame that needs
            a time to identify it has none.
    """
    steps = await _product_steps_cached(ctx, product_id, manifest_rel(product_id))
    sources = [image_path(product_id, s["imageName"]) for s in steps]
    return [(src, _frame_key(product_id, src, steps, i) or src) for i, src in enumerate(sources)]


async def _measure_all(measures: list[Callable[[], Awaitable[float]]]) -> list[float]:
    """Run each measurement, a few at a time, and return the results in order."""
    width = _asyncio.Semaphore(_ACTIVITY_WIDTH if _fs.available() else 1)

    async def _one(measure: Callable[[], Awaitable[float]]) -> float:
        async with width:
            return await measure()

    return await _asyncio.gather(*(_one(m) for m in measures))


async def _product_activity(request: Request, product_id: str) -> list[dict[str, object]]:
    """Return one entry per step of a product, for step_activity."""
    if product_id not in PRODUCTS:
        raise HTTPException(404, f"unknown product: {product_id}")
    ctx = request.app.state.context
    steps = await _product_steps_cached(ctx, product_id, manifest_rel(product_id))

    def _measure(i: int) -> Callable[[], Awaitable[float]]:
        path = image_path(product_id, steps[i]["imageName"])
        key = _frame_key(product_id, path, steps, i)
        return lambda: _activity_for(request.app, ctx, path, _product_fetcher(path), key)

    ratios = await _measure_all([_measure(i) for i in range(len(steps))])
    return [
        {"i": i, "ts": s.get("timestamp"), "activity": ratio}
        for i, (s, ratio) in enumerate(zip(steps, ratios, strict=True))
    ]


async def _radar_activity(request: Request, radar: str, moment: str) -> list[dict[str, object]]:
    """Return one entry per recent frame of a radar, for step_activity."""
    if not _fs.is_scan_radar(radar):
        raise HTTPException(404, f"unknown radar: {radar}")
    ctx = request.app.state.context
    store = getattr(request.app.state, "store", None)
    try:
        frames = await _xband_frames(radar, moment, ctx, store.pool if store else None)
    except KeyError as e:
        raise HTTPException(400, f"unknown moment: {moment}") from e

    def _measure(ts: _dt.datetime, source: str) -> Callable[[], Awaitable[float]]:
        fetcher = _xband_fs_fetcher(radar, moment, ts, source)
        return lambda: _activity_for(request.app, ctx, source, fetcher)

    ratios = await _measure_all([_measure(ts, source) for ts, source in frames])
    return [
        {"i": i, "ts": ts.isoformat(), "activity": ratio}
        for i, ((ts, _source), ratio) in enumerate(zip(frames, ratios, strict=True))
    ]


@router.get("/activity")
async def step_activity(
    request: Request,
    product_id: str | None = None,
    radar: str | None = None,
    moment: str = "Reflectivity",
) -> dict[str, object]:
    """Return the share of non-empty pixels for each step of the timeline.

    The map's time strip draws it as a small chart, which tells a quiet sky
    from a broken pipeline.

    Args:
        request: The request, for the app's context and stores.
        product_id: The product to measure.
        radar: The radar to measure, when no product is named.
        moment: The radar's moment.

    Returns:
        {n, steps: [{i, ts, activity}]}, where activity runs from 0 to 1.

    Raises:
        HTTPException: 404 for an unknown product or radar, and 400 for an
            unknown moment or a request that names neither.
    """
    if product_id:
        out = await _product_activity(request, product_id)
    elif radar:
        out = await _radar_activity(request, radar, moment)
    else:
        raise HTTPException(400, "need product_id or radar")
    return {"n": len(out), "steps": out}


@router.get("/radar_steps")
async def radar_steps(radar: str, request: Request,
                       moment: str = "Reflectivity",
                       prefix: str | None = None):
    """Manifest of recent scans for one radar/moment, parsed from the file
    names returned by xbandRadarImages. Used by the frontend when no composite
    is selected — gives the scrubber a real timeline that matches what's
    actually available upstream."""
    if not _fs.is_scan_radar(radar):
        raise HTTPException(404, f"unknown radar: {radar}")
    if prefix is None:
        try:
            prefix = moment_to_prefix(radar, moment)
        except KeyError:
            raise HTTPException(400, f"unknown moment: {moment}")
    ctx = request.app.state.context
    _store = getattr(request.app.state, "store", None)
    frames = await _xband_frames(radar, moment, ctx,
                                 _store.pool if _store else None)
    steps: list[dict[str, object]] = []
    for ts, fname in frames:
        steps.append({
            "i":         len(steps),
            "ts":        ts.isoformat(),
            "imageName": fname,
            "day":       ts.strftime("%a"),
            "date":      ts.strftime("%d-%b-%Y"),
            "time":      ts.strftime("%H:%M:%S"),
        })
    return {"radar": radar, "moment": moment, "prefix": prefix,
            "n": len(steps), "current_idx": len(steps) - 1,
            "steps": steps}


def _parse_xband_ts(filename: str):
    """Pull the datetime from a name like 'scwa_CorrReflectivity_20260515-2336.png'."""
    m = _XBAND_TS_RE.search(filename)
    if not m:
        return None
    from datetime import datetime, timezone
    try:
        d = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
        return d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def _xband_frames(radar: str, moment: str, ctx: CheckContext,
                        pool: object = None) -> list[tuple[_dt.datetime, str]]:
    """Recent frames for one radar and moment, oldest first.

    Where the frames come from depends on whether this deployment mounts the
    published tree. The profile it runs does not decide it.

    With a mount, the chain is the tree and then our own archive, and radarca
    is never asked. The bytes it served were always rendered onto that same
    tree, so fetching them over HTTP put an origin whose p90 ran 8-13 s in
    front of every scrub. The archive tier still earns its place because a
    wedged NFS mount answers neither ``listdir`` nor ``open``; it held
    95-100% of each radar's rolling window when measured on 2026-08-28, so
    the map degrades to slightly behind rather than to dark.

    Without a mount the old chain stands, archive first and radarca behind
    it. The test deployment is that case: it runs the aqpi profile with
    no ``SENTINEL_BACKEND_ROOT``, so there is no tree to read and radarca
    remains its only origin.

    Args:
        radar: Radar id as ``RADAR_FOLDER`` keys it.
        moment: Moment name in this profile's vocabulary.
        ctx: Check context, used only on the radarca path.
        pool: asyncpg pool for the archive tier, or None to skip it.

    Returns:
        (timestamp, logical source) pairs, oldest first. The source keeps the
        ``xband_chivo/<folder>/<name>`` shape the archive and the caches are
        already keyed on, so nothing stored before this change is orphaned.
    """
    if radar in NEXRAD_SITES:
        return await _nexrad_frames(radar, moment)
    folder = RADAR_FOLDER[radar]
    prefix = moment_to_prefix(radar, moment)

    if _fs.available():
        try:
            frames = await _fs.list_moment_frames(radar, moment)
        except (OSError, TimeoutError, KeyError):
            frames = []
        if frames:
            return [(ts, f"xband_chivo/{folder}/{name}") for ts, name in frames]
        sources = await _xband_listing_local(pool, folder, prefix)
    else:
        sources = await _xband_listing_cached(ctx, folder, prefix, pool)

    out: list[tuple[_dt.datetime, str]] = []
    for source in sources:
        ts = _parse_xband_ts(source)
        if ts is not None:
            out.append((ts, source))
    out.sort()
    return out


async def _nexrad_frames(radar: str,
                         moment: str) -> list[tuple[_dt.datetime, str]]:
    """Recent frames for one NEXRAD site, oldest first, off the mount alone.

    radarca serves no frames for these sites, and the archive tier has never
    held any, so a deployment with no mount has nothing to offer and says so
    with an empty list rather than a request radarca would answer with 404.

    Args:
        radar: A site in NEXRAD_SITES.
        moment: Moment name; only Reflectivity is drawn.

    Returns:
        (timestamp, logical source) pairs, oldest first, keyed
        ``nexrad_chivo/<site>/<name>`` for the caches.
    """
    if not _fs.available():
        return []
    try:
        frames = await _fs.list_moment_frames(radar, moment)
    except (OSError, TimeoutError, KeyError):
        return []
    return [(ts, f"nexrad_chivo/{radar}/{name}") for ts, name in frames]


def _xband_fs_fetcher(
    radar: str, moment: str, ts: _dt.datetime, source: str,
) -> Callable[[], Awaitable[_fs.FsResponse]] | None:
    """Fetcher for ``_serve_source``, or None when there is no mount to read.

    The timestamp comes from the listing rather than being re-parsed, because
    the two profiles name frames at different resolutions and a parser that
    knows only AQPI's minute form returns None for every XQPI frame.

    Keyed on the mount the way ``_product_fetcher`` is. Returning a fetcher
    unconditionally made every moment that was not already archived raise
    ``backend_root is not set`` out of the path join, as a 500. Reflectivity
    hid it, because it is the moment everyone looks at and so the only one
    with archive entries to answer from; Velocity, Zdr and PhiDP went
    straight through to the mount and failed on a deployment that has none.
    """
    if not _fs.available():
        return None
    name = source.rsplit("/", 1)[-1]

    async def _fetch() -> _fs.FsResponse:
        return await _fs.read_moment_image(radar, moment, name, ts)

    return _fetch


@router.get("/xband_scan.png")
async def latest_xband_scan(
    radar: str,
    request: Request,
    moment: str = "Reflectivity",
    prefix: str | None = None,
    time: str | None = None,
):
    """Per-radar scan PNG. With ``time=<ISO>``, returns the scan with the
    closest timestamp (within the rolling-1h window). Without, returns latest.

    Used by the map's per-radar overlay so it can scrub in sync with the
    composite scrubber.
    """
    _PROXY_HITS["xband_scan"] += 1
    if not _fs.is_scan_radar(radar):
        raise HTTPException(404, f"unknown radar: {radar}")
    # `prefix=` overrides moment mapping if explicitly set (for power users
    # or future automation that knows the upstream productPrefix string).
    if prefix is None:
        try:
            prefix = moment_to_prefix(radar, moment)
        except KeyError:
            raise HTTPException(400, f"unknown moment: {moment}")
    ctx = request.app.state.context
    _store = getattr(request.app.state, "store", None)
    frames = await _xband_frames(radar, moment, ctx,
                                 _store.pool if _store else None)
    if not frames:
        raise HTTPException(404, "no scans in window")

    chosen_ts, chosen = frames[-1]
    if time:
        try:
            target = _dt.datetime.fromisoformat(time.replace("Z", "+00:00"))
        except ValueError as e:
            raise HTTPException(400, f"bad time: {time}") from e
        if target.tzinfo is None:
            target = target.replace(tzinfo=_dt.timezone.utc)
        chosen_ts, chosen = min(
            frames, key=lambda f: abs((f[0] - target).total_seconds()))

    body, ct, prov = await _serve_source(
        request.app, ctx, chosen,
        fetcher=_xband_fs_fetcher(radar, moment, chosen_ts, chosen))
    return Response(
        content=body,
        media_type=ct or "image/png",
        headers={
            # Cacheable for the same reason as product_image.png, and safely
            # longer: this URL carries radar+moment+time, so it identifies
            # its content rather than a shifting index. pokeOverlays bumps
            # _forceBuster to force a refresh of the live frame.
            "cache-control": "public, max-age=60",
            "x-sentinel-cache": prov,
            "x-scan-name": chosen,
            "x-scan-ts": chosen_ts.isoformat(),
            "x-prefix": prefix,
            "x-moment": moment,
        },
    )


# ----------------------------------------------------------------------
# Stream gauges (USGS sites from radarca's stream_data.csv).
#
# The frontend's "Stream gauges" map layer needs the full site list to
# render the markers and the per-COMID time-series endpoints to populate
# the click popup. Both are proxied here so the browser stays same-origin
# (avoids CORS) and so we can cache the (effectively static) site list
# server-side instead of asking 100 browsers to fetch the 16.7 KB CSV
# every time someone toggles the layer on.
# ----------------------------------------------------------------------

import csv as _csv
import io as _io2
import time as _time

_log = _logging.getLogger(__name__)

# Module-level cache for the parsed site list, used by the HTTP fallback
# below. radarca's copy last changed on 2026-01-09, so an hour of staleness
# costs at most a late addition.
# Empty until the fallback has fetched once, then one (fetched_at, payload).
# A dict of object lost both types, so the TTL compare and the return each
# needed a cast to get past mypy.
_GAUGES_CACHE: list[tuple[float, dict[str, object]]] = []
_GAUGES_TTL_S = 3600

# === The site list ships with Sentinel ===
#
# The rows and coordinates are radarca's stream_data.csv. The site numbers and
# names were matched to USGS's station list on 2027-01-01, and Status was
# corrected then: R marks the one station per reach whose readings radarca
# serves. radarca's own list marks five others too, so don't refresh this file
# from it. Where the archive is mounted, the newest readings decide instead.
_SITES_FILE = _Path(__file__).resolve().parents[2] / "reference" / "stream_sites.csv"

# Read once. The file cannot change while the process runs, so the read is
# done when this holds an entry, and that entry may itself be None for a
# deployment with no file. Empty is "not looked yet", which a plain
# `None` sentinel could not say without a second flag.
_SITES_CACHE: list[list[dict[str, object]] | None] = []

# The readings change once an hour. After a failed read the last ones are kept
# for a minute, so a dead mount isn't asked on every page load.
_LIVE_SITES_TTL_S = 300
_LIVE_SITES_RETRY_S = 60


@_dataclass(frozen=True)
class _LiveSites:
    """The gauge list as the newest readings describe it."""

    at: float
    """When it was made, in seconds since the epoch."""
    ttl_s: float
    sites: list[dict[str, object]]
    readings: dict[str, _streams.Reading] | None
    """None until a read has worked."""

    def is_fresh(self, now: float) -> bool:
        """Tell whether the list still holds. A clock that was set back makes it old."""
        return 0 <= now - self.at < self.ttl_s


# The newest list, once there is one.
_LIVE_SITES_CACHE: list[_LiveSites] = []
# The usual flows of the readings' days.
_NORMALS: _flow.Normals = {}
# One request reads the file, and the others wait for its answer.
_LIVE_SITES_LOCK = _asyncio.Lock()


async def _usual_flows(days: frozenset[str]) -> _flow.Normals:
    """Load the usual flows of some days, and keep them until other days are asked for.

    Args:
        days: The days, as MM-DD.

    Returns:
        The usual flows. Empty when the file can't be used, which leaves the
        gauges without a class.
    """
    if not days <= _NORMALS.keys():
        try:
            loaded = await _asyncio.to_thread(_flow.read_normals, days)
        except Exception:  # noqa: BLE001  a map without colors is better than one without gauges
            _log.warning("gauge list: the flow percentiles can't be used", exc_info=True)
            return {}
        _NORMALS.clear()
        _NORMALS.update(loaded)
    return _NORMALS


async def _with_live_status(sites: list[dict[str, object]], now: float) -> list[dict[str, object]]:
    """Mark the gauges that reported in the last day, and rank their flow.

    Args:
        sites: The vendored list.
        now: Seconds since the epoch.

    Returns:
        The list as `flow_percentiles.describe` gives it. Where the newest
        readings can't be read, the last ones stand in and lose their rank
        with age, and without any this is the vendored list.
    """
    at = _dt.datetime.fromtimestamp(now, _dt.UTC)
    async with _LIVE_SITES_LOCK:
        last = _LIVE_SITES_CACHE[0] if _LIVE_SITES_CACHE else None
        if last is not None and last.is_fresh(now):
            return last.sites
        readings: dict[str, _streams.Reading] | None
        try:
            readings = await _streams.latest_readings(at)
            ttl_s = _LIVE_SITES_TTL_S
        except (OSError, TimeoutError, _streams.BadStreamFileError):
            _log.warning("gauge list: the newest readings can't be read", exc_info=True)
            readings = last.readings if last is not None else None
            ttl_s = _LIVE_SITES_RETRY_S
        marked = sites
        if readings is not None:
            normals = await _usual_flows(_flow.days_needed(readings, at))
            marked = _flow.describe(sites, readings, normals, at)
        _LIVE_SITES_CACHE[:] = [_LiveSites(now, ttl_s, marked, readings)]
        return marked


def _parse_sites(text: str) -> list[dict[str, object]]:
    """Parse the site list into the shape the map's marker layer wants.

    A row missing a column or carrying an unreadable coordinate is dropped.
    The HTTP path has always done that, so neither origin fails a whole list
    over one bad row.

    29 of the 468 rows name a COMID that another row already names, at
    coordinates a few hundred meters away. Both are kept, because they are two
    real gauge sites sharing one forecast reach, and collapsing them would
    move a marker off its own gauge.

    Args:
        text: The CSV as published.

    Returns:
        One entry per usable row, in file order.
    """
    sites: list[dict[str, object]] = []
    for row in _csv.DictReader(_io2.StringIO(text)):
        try:
            sites.append({
                "comid": row["COMID"],
                "lat": float(row["LatSite"]),
                "lon": float(row["LonSite"]),
                "status": row["Status"],
                "name": (row.get("Name") or "").strip(),
                "site_no": (row.get("SiteNo") or "").strip(),
                "kind": (row.get("Kind") or "").strip(),
                "tidal": (row.get("Tidal") or "").strip() == "yes",
            })
        except (KeyError, TypeError, ValueError):
            continue
    return sites


def _read_sites_blocking() -> list[dict[str, object]] | None:
    """The vendored site list, or None when the file is missing or empty."""
    try:
        text = _SITES_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    return _parse_sites(text) or None


@router.get("/stream_gauges")
async def stream_gauges(request: Request) -> dict[str, object]:
    """The USGS site list the map draws its stream-gauge markers from.

    Served from the copy that ships with Sentinel. A deployment whose file is
    missing falls back to radarca, cached in process for an hour, so an image
    built without the file still draws markers instead of an empty layer.

    Args:
        request: The request, for the HTTP client on the fallback path.

    Returns:
        {count: int, sites: [{comid, lat, lon, status, name, site_no, kind,
        tidal}]},
        where status is 'R' for a gauge with observations and 'B' for any
        other. With the archive mounted that is one that reported in the last
        day, and otherwise one whose readings radarca serves. The kind is
        river, canal, reservoir, or release. The last three are empty where
        the list has no such column.

        With the archive mounted, a gauge read in the last 4 hours also has
        flow_m3s and flow_at. One that USGS's percentiles can rank has
        percentile (a whole number), percentile_bound ('below' or 'above' for
        a flow beyond the lowest or highest published percentile, else ''),
        flow_class (much_below, below, normal, above, or much_above), and
        flow_day, the calendar day it was compared with, as MM-DD. A tidal
        gauge is ranked by the mean of its last 24 hours, in flow_mean_m3s.

    Raises:
        HTTPException: 502 when the file is absent and radarca cannot be
            reached or answers with something unusable.
    """
    if not _SITES_CACHE:
        _SITES_CACHE.append(await _asyncio.to_thread(_read_sites_blocking))
    vendored = _SITES_CACHE[0]
    now = _time.time()
    if vendored is not None:
        if _streams.available():
            vendored = await _with_live_status(vendored, now)
        return {"count": len(vendored), "sites": vendored}

    if _GAUGES_CACHE and now - _GAUGES_CACHE[0][0] < _GAUGES_TTL_S:
        return _GAUGES_CACHE[0][1]
    ctx = request.app.state.context
    try:
        r = await _radarca_get(ctx, "/data/stream_data.csv")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            502, f"Upstream unavailable: {humanize_error(e)}") from e
    if r.status_code != 200:
        raise HTTPException(502, f"Upstream returned HTTP {r.status_code}")
    sites = _parse_sites(r.text)
    payload: dict[str, object] = {"count": len(sites), "sites": sites}
    _GAUGES_CACHE.clear()
    _GAUGES_CACHE.append((now, payload))
    return payload


def _stream_time(ts: str) -> _dt.datetime:
    """Parse the time the map asks for, a UTC hour or a whole day."""
    for form in ("%Y%m%d_%H", "%Y%m%d"):
        try:
            at = _dt.datetime.strptime(ts, form).replace(tzinfo=_dt.UTC)
        except ValueError:
            continue
        # The look-back can't go below year 1.
        if at.year >= 2000:
            return at
    raise HTTPException(400, "ts must be YYYYMMDD_HH or YYYYMMDD")


async def _stream_data_from_archive(comid: str, site: str, kind: str, ts: str) -> _streams.Reply:
    """Read one gauge's flow from the archive.

    Args:
        comid: The reach, for a forecast.
        site: The USGS station number, for observations.
        kind: ``forecast`` or ``observed``.
        ts: The UTC hour or day asked for.

    Returns:
        The reply in radarca's shape.

    Raises:
        HTTPException: 400 for an unreadable time, 502 when the file can't be used, or 504 when
            the archive doesn't answer.
    """
    at = _stream_time(ts)
    try:
        if kind == "forecast":
            return await _streams.forecast_reply(comid, at, _dt.datetime.now(_dt.UTC))
        return await _streams.observed_reply(site, at)
    except TimeoutError as e:
        raise HTTPException(504, "the archive didn't answer in time") from e
    except _streams.BadStreamFileError as e:
        raise HTTPException(502, f"the stream file can't be used: {e}") from e
    except OSError as e:
        raise HTTPException(502, f"the archive can't be read: {humanize_error(e)}") from e


@router.get("/stream_data")
async def stream_data(
    comid: str, kind: str, ts: str, request: Request, site: str = ""
) -> dict[str, object]:
    """Serve one gauge's flow, for the chart in its popup.

    Read from the archive where it is mounted, and from radarca otherwise. In
    the archive the forecast is by reach and the observations are by station.
    radarca has both by reach.

    Args:
        comid: The reach's COMID.
        kind: ``forecast`` or ``observed``.
        ts: The UTC hour as YYYYMMDD_HH, or a day as YYYYMMDD.
        request: The request, for the HTTP client when radarca is asked.
        site: The USGS station number, for observations from the archive.

    Returns:
        ``headers`` and ``values`` in radarca's shape. Without a series they
        hold only the gauge, or nothing.

    Raises:
        HTTPException: 400 for a bad kind or time, 502 when the source can't
            be read, or 504 when the archive doesn't answer.
    """
    if kind not in ("forecast", "observed"):
        raise HTTPException(400, "kind must be 'forecast' or 'observed'")
    if _streams.available():
        return await _stream_data_from_archive(comid, site, kind, ts)
    path = (
        f"/api/get_stream_data/{comid}/{ts}"
        if kind == "forecast"
        else f"/api/get_observed_stream_data/{comid}/{ts}"
    )
    ctx = request.app.state.context
    try:
        r = await _radarca_get(ctx, path)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Upstream unavailable: {humanize_error(e)}")
    if r.status_code != 200:
        raise HTTPException(502, f"Upstream returned HTTP {r.status_code}")
    try:
        return r.json()
    except Exception:
        raise HTTPException(502, "Upstream returned malformed JSON")


# ----------------------------------------------------------------------
# Per-elevation tilt imagery (CSU Web Radar Display).
#
# radarca's /api/xbandRadarImages serves a single pre-rendered tilt per
# moment. The separate radar-display app exposes the full per-elevation
# PPI stack: for each X-band radar, 4 elevation folders × 3 moments × 7
# frames (frame 0 = newest, ~2-min cadence). Each frame is a 665×665
# georeferenced PPI PNG plus a radar_plot_<n>.json carrying the center
# lat/lon, MaxRange, and scan angle.
#
# We proxy it to dodge CORS. Historically also to work around an EXPIRED
# TLS certificate on that host, which is why this client exists separately
# at all.
# ----------------------------------------------------------------------

import os as _os

import httpx as _httpx

_RD_BASE = "https://radardisplay.engr.colostate.edu"

# === TLS verification is ON again as of 2026-09-05 ===
#
# radar-display's certificate expired in 2026-05 and this client was created
# with verify=False to keep tilt imagery working. The certificate was renewed
# on 2026-07-14 (valid to 2026-10-12) and a verified request now returns 200 —
# so the workaround outlived its cause by roughly seven weeks, unnoticed,
# because nothing was watching for the condition to clear. A disabled safety
# check with no expiry is indistinguishable from a permanent one.
#
# layer0.net.radardisplay_tls now verifies the certificate on a schedule and
# warns before it lapses, so the next expiry is caught in advance rather than
# discovered by every tilt request failing at once. If it does lapse and an
# operator needs imagery back immediately, SENTINEL_RD_VERIFY_TLS=0 restores
# the old behavior — deliberately an env var, so the choice is visible in the
# deployment rather than buried in a source file.
_RD_VERIFY = _os.environ.get("SENTINEL_RD_VERIFY_TLS", "1") not in ("0", "false", "no")
_rd_client_inst: "_httpx.AsyncClient | None" = None


def _rd_client() -> "_httpx.AsyncClient":
    global _rd_client_inst
    if _rd_client_inst is None:
        _rd_client_inst = _httpx.AsyncClient(verify=_RD_VERIFY, timeout=12.0)
    return _rd_client_inst


# X-band radars present in the radar-display directory. CBAND + NEXRAD
# are not served there.
_TILT_RADARS = {"XEBY", "XSCR", "XSCV", "XSCW", "XSWR"}
_TILT_MOMENTS = {"reflectivity", "velocity", "copolarcorrelation"}
_TILT_FRAMES = 7  # _0.._6

# radar-display gets its own concurrency cap. It is a different origin from
# radarca with different characteriztics — small files, fast responses
# (~40 ms observed) — so it tolerates more parallelism, but "more" is not
# "unbounded": tilt_steps alone fans out to 7 JSON fetches per call, and the
# prewarmer walks 60 streams.
_RD_SEM = _asyncio.Semaphore(6)

# === Load-bearing: radar-display stamps frames in MOUNTAIN time ===
#
# The JSON `Time.Value` is a naive string like "Sat, 05 Sep 2026 13:54:35"
# with no offset and no zone name. It is NOT UTC and it is not the radars'
# own local time either — the radars are in California, but radar-display is
# hosted at CSU, so the stamps are America/Denver. Verified 2026-09-05: frame
# 0 read 13:56:55 while UTC was 19:58:02 and Denver was 13:58:02.
#
# This matters because the archive keys tilt frames by their capture time. A
# naive parse would file every frame 6-7 hours out, and the error would change
# twice a year with DST, so the archive would be quietly wrong in a way that
# looks like a clock problem rather than a parsing one.
_RD_TZ = _ZoneInfo("America/Denver")
_RD_TS_FMT = "%a, %d %b %Y %H:%M:%S"
_RD_SOURCE_PREFIX = "radar_display/"


def _rd_parse_ts(raw: str | None):
    """radar-display's naive Mountain-time stamp -> aware UTC datetime."""
    if not raw:
        return None
    try:
        naive = _dt.datetime.strptime(raw.strip(), _RD_TS_FMT)
    except (ValueError, TypeError):
        return None
    return naive.replace(tzinfo=_RD_TZ).astimezone(_dt.timezone.utc)


def _tilt_source_key(radar: str, el: int, moment: str, ts_utc) -> str:
    """Logical archive key for one tilt frame.

    Keyed by CAPTURE TIME, never by frame index. The frame index is a
    position in a rolling 7-deep window that shifts every ~140 s, so
    `..._0.png` names a different image minute to minute — keying on it would
    make the archive collide with itself and make history unqueryable.
    """
    return (f"{_RD_SOURCE_PREFIX}{radar}/el_{el}/{moment}/"
            f"{ts_utc.strftime('%Y%m%dT%H%M%SZ')}.png")


# How far from the requested instant an archived frame may be and still count
# as "what it looked like then". Frames land every ~140 s, so in continuous
# coverage the nearest is always well inside this; the bound only matters
# across a gap, where returning an hour-old frame would be a quiet lie.
_TILT_NEAREST_TOLERANCE_S = 600


async def _nearest_archived_tilt(pool, radar: str, el: int, moment: str, target):
    """Archive key of the frame nearest ``target``, or None.

    Needed because tilt frames are keyed by capture instant and captures land
    on the origin's own ~140 s cadence, so an exact-second key almost never
    matches what a scrubber asks for. Without this the archive-only path could
    only answer requests that named a capture second exactly — which made the
    "archive reaches back past the live window" behavior true in storage and
    useless in practice.

    The embedded timestamp is fixed-width and UTC, so lexical order is
    chronological order and the two candidates either side of the target can be
    found with plain index range scans.
    """
    if pool is None:
        return None
    prefix = f"{_RD_SOURCE_PREFIX}{radar}/el_{el}/{moment}/"
    key = f"{prefix}{target.strftime('%Y%m%dT%H%M%SZ')}.png"
    rows = await pool.fetch(
        """
        (SELECT source FROM image_index
          WHERE source LIKE $1 || '%' AND source <= $2
          ORDER BY source DESC LIMIT 1)
        UNION ALL
        (SELECT source FROM image_index
          WHERE source LIKE $1 || '%' AND source > $2
          ORDER BY source ASC LIMIT 1)
        """,
        prefix, key,
    )
    best, best_delta = None, None
    for r in rows:
        src = r["source"]
        stamp = src.rsplit("/", 1)[-1].removesuffix(".png")
        try:
            when = _dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=_dt.timezone.utc)
        except ValueError:
            continue
        delta = abs((when - target).total_seconds())
        if best_delta is None or delta < best_delta:
            best, best_delta = (src, when), delta
    if best is None or best_delta > _TILT_NEAREST_TOLERANCE_S:
        return None
    return best


# Short-TTL memo of the per-(radar, el, moment) frame list. One tilt_steps
# call is 7 JSON fetches; without this, every image request would repeat them.
# Frames advance every ~140 s, so 45 s of staleness costs at most a slightly
# late newest-frame while collapsing a scrub into one metadata pass.
_TILT_TTL_S = 45.0
_TILT_CACHE: dict[str, tuple[float, list]] = {}


async def _tilt_steps_raw(radar: str, el: int, moment: str) -> list[dict]:
    """Frame list for one tilt: [{frame, ts, ts_utc}], newest first."""
    key = f"{radar}/{el}/{moment}"
    hit = _TILT_CACHE.get(key)
    now = _time_mod.monotonic()
    if hit is not None and hit[0] > now:
        return hit[1]

    async def _fetch_http(frame: int) -> dict[str, Any] | None:
        url = f"{_RD_BASE}/{radar}/json/el_{el}/radar_plot_{frame}.json"
        try:
            async with _RD_SEM:
                r = await _rd_client().get(url)
            if r.status_code != 200:
                return None
            doc = r.json()
        # Was a blind `except Exception`. Narrowed to what this can actually
        # raise: httpx for the transport and ValueError for a body that is
        # not JSON, which json.JSONDecodeError subclasses.
        except (_httpx.HTTPError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    async def _fetch_fs(frame: int) -> dict[str, Any] | None:
        # Same failure shape as the HTTP path: a frame that cannot be read is
        # None and drops out of the list, rather than failing the whole call.
        try:
            return await _fs.read_tilt_json(radar, el, frame)
        except (ValueError, TimeoutError, OSError):
            return None

    # The mount wins when there is one. radar-display serves this tree
    # verbatim, so the two paths return the same object, and reading it off
    # disk takes 7 JSON fetches per call off an origin whose certificate has
    # already lapsed once.
    _fetch = _fetch_fs if _fs.tilt_available() else _fetch_http
    results = await _asyncio.gather(*[_fetch(f) for f in range(_TILT_FRAMES)])
    steps = []
    for f, j in enumerate(results):
        if j is None:
            continue
        raw = (j.get("Time", {}) or {}).get("Value")
        steps.append({"frame": f, "ts": raw, "ts_utc": _rd_parse_ts(raw), "_raw": j})
    _TILT_CACHE[key] = (now + _TILT_TTL_S, steps)
    return steps


def _tilt_guard(radar: str, el: int, moment: str) -> None:
    if radar not in _TILT_RADARS:
        raise HTTPException(404, f"no tilt imagery for radar {radar}")
    if moment not in _TILT_MOMENTS:
        raise HTTPException(400, f"unknown moment {moment}")
    if el < 1 or el > 4:
        raise HTTPException(400, "el must be 1..4")


@router.get("/tilt_steps")
async def tilt_steps(radar: str, el: int, moment: str):
    """Metadata + per-frame timestamps for a (radar, elevation) tilt.

    Frame 0 is newest. Each step carries both the origin's raw stamp and the
    UTC instant it denotes, so the frontend can label and scrub the loop
    without needing to know that radar-display reports Mountain time.
    """
    _tilt_guard(radar, el, moment)
    steps = await _tilt_steps_raw(radar, el, moment)
    if not steps:
        raise HTTPException(502, "radar-display returned no tilt frames")
    newest = steps[0]["_raw"]
    return {
        "radar": radar,
        "el": el,
        "moment": moment,
        "center": [newest["Longitude"]["Value"], newest["Latitude"]["Value"]],
        "range_km": newest["MaxRange"]["Value"],
        "angle": newest["Scan"]["Angle"]["Value"],
        "steps": [
            {"frame": st["frame"], "ts": st["ts"],
             "ts_utc": st["ts_utc"].isoformat() if st["ts_utc"] else None}
            for st in steps
        ],
    }


@router.get("/tilt_image.png")
async def tilt_image(radar: str, el: int, moment: str, request: Request,
                     frame: int = 0, time: str | None = None):
    """One per-elevation PPI PNG, served cheapest-source-first.

    Until v0.2.3 this went straight to radar-display on every request with
    `cache-control: no-store` and none of the protections the radarca image
    paths have had since 2026-08-27 — no LRU, no single-flight, no negative
    cache, no concurrency cap, no archive. Scrubbing a tilt loop is exactly
    the workload those were built for, against an origin that had none of them.

    With `time=<ISO>`, returns the frame nearest that instant. Because every
    frame we serve is archived, this reaches back past radar-display's own
    7-frame (~16 min) window: the archive is deeper than the origin. A frame
    outside the live window is served from the archive or 404s — never
    re-requested upstream, because no URL still names it.
    """
    _tilt_guard(radar, el, moment)
    _PROXY_HITS["tilt_image"] += 1
    ctx = request.app.state.context

    if time is not None:
        try:
            target = _dt.datetime.fromisoformat(time.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, f"bad time: {time}")
        if target.tzinfo is None:
            target = target.replace(tzinfo=_dt.timezone.utc)
        steps = await _tilt_steps_raw(radar, el, moment)
        live = [st for st in steps if st["ts_utc"] is not None]
        best = min(live, key=lambda st: abs((st["ts_utc"] - target).total_seconds()),
                   default=None)
        # Inside the live window we can still fetch it; outside, the archive is
        # the only possible source, so snap the key to the requested instant.
        if best is not None and abs((best["ts_utc"] - target).total_seconds()) <= 90:
            ts_utc, frame, archive_only = best["ts_utc"], best["frame"], False
        else:
            # Outside the live window the archive is the only possible source,
            # and it holds frames on the origin's cadence rather than on the
            # second the caller happened to ask for — so resolve to the nearest
            # captured frame instead of demanding an exact match.
            store = getattr(request.app.state, "store", None)
            hit = await _nearest_archived_tilt(
                store.pool if store else None, radar, el, moment, target)
            if hit is None:
                raise HTTPException(
                    404, f"no archived {moment} frame for {radar} el_{el} near {time}")
            _src, ts_utc = hit
            archive_only = True
    else:
        if frame < 0 or frame >= _TILT_FRAMES:
            raise HTTPException(400, f"frame out of range (0..{_TILT_FRAMES - 1})")
        steps = await _tilt_steps_raw(radar, el, moment)
        match = next((st for st in steps if st["frame"] == frame), None)
        if match is None or match["ts_utc"] is None:
            raise HTTPException(
                502, f"no timestamp for {radar} el_{el} {moment} frame {frame}")
        ts_utc, archive_only = match["ts_utc"], False

    source = _tilt_source_key(radar, el, moment, ts_utc)
    url = f"{_RD_BASE}/{radar}/images/el_{el}/{moment}_{frame}.png"

    async def _fetch_http() -> _httpx.Response:
        async with _RD_SEM:
            try:
                return await _rd_client().get(url)
            # Was a blind `except Exception`. httpx.HTTPError covers the
            # transport, and RuntimeError is what a closed client raises.
            except (_httpx.HTTPError, RuntimeError) as e:
                raise HTTPException(
                    502,
                    f"radar-display unavailable: {humanize_error(e)}") from e

    async def _fetch_fs() -> _fs.FsResponse:
        try:
            return await _fs.read_tilt_image(radar, el, moment, frame)
        except TimeoutError as e:
            raise HTTPException(
                502,
                f"tilt mount read timed out after {_fs.FS_TIMEOUT_S:g}s") from e
        except (ValueError, OSError) as e:
            raise HTTPException(
                502, f"tilt mount unreadable: {humanize_error(e)}") from e

    # The mount wins when there is one, the same way _product_fetcher does.
    # The source key is unchanged either way, so the archive, the LRU, the
    # single-flight and the negative cache all carry over and a deployment
    # that gains the mount keeps every frame it already captured.
    on_disk = _fs.tilt_available()
    body, ct, prov = await _serve_source(
        request.app, ctx, source,
        fetcher=_fetch_fs if on_disk else _fetch_http,
        origin_url=None if on_disk else url,
        archive_only=archive_only,
    )
    return Response(
        content=body,
        media_type=ct,
        headers={
            # Frame bytes are immutable once captured — the key is the capture
            # instant, not a rolling index — so the browser may keep them.
            "cache-control": "public, max-age=300",
            "x-tilt-angle-el": str(el),
            "x-tilt-ts": ts_utc.isoformat(),
            "x-sentinel-cache": prov,
        },
    )
