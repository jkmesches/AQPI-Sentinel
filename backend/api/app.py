"""FastAPI app factory. Lifespan owns the store + scheduler lifecycle."""
from __future__ import annotations
import asyncio
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import asyncpg
from fastapi import FastAPI

from ..alarms.engine import AlarmEngine
from ..archive.backfill import (  # noqa: TID252  the package imports relatively throughout
    BACKFILL_PRODUCTS, Pool, backfill_observations)
from ..alarms.models import load_config_from_db_or_yaml
from ..checks.network import NetworkMonitor
from ..checks.transports import CheckContext
from ..checks.transports.browser import BrowserClient
from ..checks.transports.http import HttpClient
from ..config import (
    CAMERA_ALERT_OFFICE,
    CAMERA_ARCHIVE_ENABLED,
    COMPOSITE_COUNT_ENABLED,
    COSMOS_SKILL_ENABLED,
    SETTINGS,
    VITALS_SERVERS,
)
from ..db.store import Store
from ..registry import CHECKS, all_stages
from ..scheduler import Scheduler
from .routes import admin as admin_routes
from .routes import digest as digest_routes
from .routes import ack as ack_routes
from .routes import alarms as alarms_routes
from .routes import auth as auth_routes
from .routes import cameras as cameras_routes
from .routes import checks as checks_routes
from .routes import cosmos_skill as cosmos_skill_routes
from .routes import users as users_routes
from .routes import debug as debug_routes
from .routes import history as history_routes
from .routes import push as push_routes
from .routes import radars as radars_routes
from .routes import silences as silences_routes
from .routes import status as status_routes
from .routes import upstream as upstream_routes
from .routes import vitals as vitals_routes
from .ws import ConnectionManager, router as ws_router

if TYPE_CHECKING:
    from ..camera_archive.task import CameraArchiveTask
    from ..composite_files.task import CompositeCountTask
    from ..cosmos_skill.task import CosmosSkillTask

log = logging.getLogger(__name__)


async def _backfill_observations(pool: Pool) -> None:
    """Write observation rows for frames archived before captures wrote them.

    Args:
        pool: The store's connection pool.
    """
    for product_id in BACKFILL_PRODUCTS:
        try:
            _ = await backfill_observations(pool, product_id)
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError,
                TimeoutError, ValueError) as e:
            # The explorer then lacks the older frames until the next start,
            # which tries again; the live capture is unaffected.
            log.warning("observation backfill for %s failed: %s", product_id, e)


async def _start_cosmos_skill(pool: Pool | None) -> CosmosSkillTask | None:
    """Arm the daily CoSMoS skill score, or return None when it is off or cannot start.

    Args:
        pool: The store's connection pool, None before the store connects.

    Returns:
        The running task, or None.
    """
    if pool is None or not COSMOS_SKILL_ENABLED or SETTINGS.backend_root is None:
        return None
    try:
        # Imported here: netCDF4 loads only on a deployment that runs CoSMoS.
        from ..cosmos_skill.task import build_task  # noqa: PLC0415  # see above

        task = build_task(pool, SETTINGS.data_dir, SETTINGS.backend_root)
        await task.start()
    except Exception:
        log.exception("cosmos skill: not started, the rest of sentinel runs without it")
        return None
    return task


async def _start_composite_count(pool: Pool | None) -> CompositeCountTask | None:
    """Arm the daily composite file count, or return None when it is off or cannot start.

    Args:
        pool: The store's connection pool, None before the store connects.

    Returns:
        The running task, or None.
    """
    if pool is None or not COMPOSITE_COUNT_ENABLED or SETTINGS.backend_root is None:
        return None
    try:
        from ..composite_files.task import build_task  # noqa: PLC0415  # inside the guard

        task = build_task(pool, SETTINGS.backend_root)
        await task.start()
    except Exception:
        log.exception("composite count: not started, the rest of sentinel runs without it")
        return None
    return task


def _start_camera_archive() -> CameraArchiveTask | None:
    """Start saving the camera pictures, or return None when it is off or cannot start.

    Returns:
        The running task, or None.
    """
    if not CAMERA_ARCHIVE_ENABLED:
        return None
    try:
        from ..camera_archive.task import build_task  # noqa: PLC0415  # inside the guard

        task = build_task(
            SETTINGS.archive_root,
            SETTINGS.storage_marker,
            SETTINGS.camera_keep_days,
            CAMERA_ALERT_OFFICE,
        )
        task.start()
    except Exception:
        log.exception("camera archive: not started, the rest of sentinel runs without it")
        return None
    return task


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("starting sentinel — %d checks registered, stages=%s",
             len(CHECKS), sorted(all_stages()))
    store = Store(SETTINGS.db_url)
    await store.connect()
    # In the background, because it scans image_archive (3.2 M rows on the
    # test deployment), and kept on app.state so the task is not collected.
    if SETTINGS.archive_enabled and store.pool is not None:
        app.state.backfill_task = asyncio.create_task(
            _backfill_observations(store.pool), name="observation-backfill")

    # Bootstrap the threshold registry — seeds from config.py defaults on
    # first boot, otherwise loads the admin-managed blob. Every check reads
    # values through backend.thresholds.get_*; init() must complete before
    # the scheduler starts evaluating.
    from .. import thresholds as _thresholds
    await _thresholds.init(store.pool)

    # Bootstrap the first admin from env vars on a fresh database. No-op
    # if users already exist.
    if SETTINGS.admin_email and SETTINGS.admin_password:
        from .. import auth as _A
        created = await _A.bootstrap_admin(
            store.pool,
            email=SETTINGS.admin_email,
            password=SETTINGS.admin_password,
            display_name=SETTINGS.admin_display_name or None,
        )
        if created:
            log.info("bootstrapped first admin: %s", SETTINGS.admin_email)

    ws = ConnectionManager()
    app.state.ws = ws

    alerts_cfg = await load_config_from_db_or_yaml(store.pool)
    # Canonical SMTP comes from settings.smtp (managed by /admin/email). Adapt
    # onto alerts_cfg.smtp so the existing EmailSink interface keeps working.
    from ..auth.email import load_smtp_settings, to_alerts_smtp_dict
    from ..alarms.models import SmtpConfig as _SmtpConfig
    settings_smtp = await load_smtp_settings(store.pool)
    if settings_smtp is not None:
        try:
            alerts_cfg.smtp = _SmtpConfig.model_validate(to_alerts_smtp_dict(settings_smtp))
        except Exception:
            log.exception("settings.smtp present but invalid; falling back to alerts.yaml smtp")
    engine = AlarmEngine(store, alerts_cfg)
    # alarm events → all WS clients
    async def _push_alarm(event_type, payload):
        await ws.broadcast({"type": event_type, "alarm": payload})
    engine.add_listener(_push_alarm)

    # Web Push fires from the listener list, outside the escalation tick,
    # so the listener applies the silence and record-only rules itself.
    from .. import push as _push  # noqa: TID252  package convention
    from ..alarms.web_push import make_listener as _make_push_listener  # noqa: TID252  package convention
    engine.add_listener(_make_push_listener(store, _push.dispatch_push))

    await engine.start()

    net = NetworkMonitor()
    await net.start()
    ctx = CheckContext(
        http=HttpClient(), browser=BrowserClient(),
        network=net, pool=store.pool,
    )
    sched = Scheduler(store, ctx, engine=engine)
    # === Load-bearing: broadcast ONLY on status transitions ===
    #
    # Without this gate (e.g. if you replace `_maybe_broadcast` with
    # `lambda r: ws.broadcast(...)` to "fix" missed updates), idle tabs
    # accumulate ~30 events/min × N reactive subscribers/event. After
    # 10-15 min the browser tab JS thread wedges. This was the actual
    # root cause of recurring "frozen tab" reports.
    #
    # `prev_status: None` on the first event distinguishes first-seen
    # from a real transition (so the pulse animation doesn't fire on
    # initial load). The 5s polling refresh on the frontend keeps
    # non-transition state (summaries, ages) fresh on its own.
    #
    # Side note: metric samples (sparkline data) ride on these
    # transition events, which means sparklines update only on
    # transitions + every 5s polling tick. That's plenty for an
    # at-a-glance dashboard; finer-grained streaming can be added
    # per-page if needed (separate WS channel).
    _last_broadcast_status: dict[str, str] = {}

    def _maybe_broadcast(r):
        key = r.check_id
        prev = _last_broadcast_status.get(key)
        if prev == r.status:
            return
        _last_broadcast_status[key] = r.status
        asyncio.create_task(ws.broadcast({
            "type": "run",
            "run": {
                "check_id":    r.check_id,
                "target":      r.target,
                "stage":       r.stage,
                "status":      r.status,
                "prev_status": prev,                 # None on first event
                "started_at":  r.started_at.isoformat(),
                "finished_at": r.finished_at.isoformat(),
                "summary":     r.summary,
                "metrics":     r.metrics,
            },
        }))

    sched.on_result = _maybe_broadcast
    await sched.start()

    # Daily offload of aged rows to cold storage. No-op unless a retention
    # window is configured; see backend/retention.py.
    from ..retention import RetentionTask
    retention = RetentionTask(store.pool, SETTINGS)
    await retention.start()

    app.state.store = store
    app.state.scheduler = sched
    app.state.context = ctx
    app.state.engine = engine
    app.state.retention = retention

    # Background capture of every moment + tilt. Off unless
    # SENTINEL_PREWARM_ENABLED=1. Started last, and only after app.state is
    # fully populated, because it reaches back through the proxy's
    # _serve_source and would otherwise race the attributes it needs.
    from ..prewarm import Prewarmer
    prewarm = Prewarmer(app)
    await prewarm.start()
    app.state.prewarm = prewarm

    from ..frame_warm import FrameWarmer

    frame_warmer = FrameWarmer(ctx)
    frame_warmer.start()

    # Daily activity report. Config lives in settings.digest so the admin UI
    # can change the hour or the recipients without a redeploy; disabled until
    # someone gives it a recipient.
    from ..digest import DigestTask
    from .routes.digest import load_config as _digest_cfg
    digest = DigestTask(app, await _digest_cfg(store.pool))
    await digest.start()
    app.state.digest = digest

    # Daily CoSMoS skill score. Off where the cycle manifest checks are off, and
    # nothing it does can stop the app: a failure to arm it is logged and the
    # rest of Sentinel runs without it.
    cosmos_skill = await _start_cosmos_skill(store.pool)
    composite_count = await _start_composite_count(store.pool)
    camera_archive = app.state.camera_archive = _start_camera_archive()
    try:
        yield
    finally:
        if camera_archive is not None:
            await camera_archive.stop()
        if cosmos_skill is not None:
            try:
                await cosmos_skill.stop()
            except Exception:
                log.exception("cosmos skill: stopping failed")
        if composite_count is not None:
            await composite_count.stop()
        await digest.stop()
        await frame_warmer.stop()
        await prewarm.stop()
        await retention.stop()
        await sched.stop()
        await engine.stop()
        await ctx.aclose()
        await store.close()
        log.info("sentinel stopped")


def create_app() -> FastAPI:
    # Mount auto-docs under /api/ so the existing reverse-proxy convention
    # (/api/* → backend, everything else → frontend) routes them correctly.
    # FastAPI's defaults sit at /docs + /redoc which would hit the frontend.
    from .._version import __version__
    app = FastAPI(
        title="Sentinel",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    # === CORS: the `allow_credentials=False` choice is load-bearing ===
    #
    # Frontend (:3000) and backend (:8000) are cross-origin in prod
    # (no reverse proxy on the LAN). Auth uses Authorization: Bearer
    # headers, NOT cookies. Do NOT add `allow_credentials=True` and
    # then leave `allow_origins=["*"]` — browsers refuse to send the
    # Authorization header in that combination (it requires an exact
    # origin match for credentialed requests). This bit us in early
    # prod: side panels stayed empty, console showed "CORS missing
    # allow-origin" while the response looked fine in curl. If you
    # ever switch auth back to cookies, you'll need to enumerate
    # allowed origins explicitly (or proxy + same-origin).
    # Attribute upstream requests made while serving an HTTP request to the
    # `proxy` bucket. Without this, map traffic and scheduled monitoring share
    # one set of counters, and the read-timeout ratio stops meaning anything
    # about upstream health — see set_http_caller in transports/http.py.
    from ..checks.transports.http import set_http_caller, reset_http_caller

    @app.middleware("http")
    async def _tag_http_caller(request, call_next):
        token = set_http_caller("proxy")
        try:
            return await call_next(request)
        finally:
            reset_http_caller(token)

    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["x-sentinel-cache"],
    )

    # /api/version — tiny endpoint the frontend footer fetches once.
    # Keeps the version string single-sourced from backend/_version.py
    # so we don't drift the FE and BE on release bumps.
    from fastapi import APIRouter
    version_router = APIRouter(prefix="/api")
    @version_router.get("/version")
    async def _version() -> dict:
        # `profile` and `site_name` ride along here because the frontend had no
        # way to learn which radar network it was serving. It could not adapt
        # even in principle: branding, radar metadata and the map extents were
        # each hard-coded to AQPI independently, so an XQPI instance showed
        # "AQPI Sentinel", claimed radarca as its data source on a page that
        # never contacts radarca, and listed nine Bay Area radars with no FLOW.
        # One endpoint the frontend already polls, rather than a fourth table.
        from ..config import (COMP_EXTENT,  # noqa: TID252  file convention
                              COMP_EXTENT_PROVISIONAL,
                              COMPOSITE_PRODUCT, DATA_SOURCE,
                              HAS_DISPLAY_SERVERS, HAS_RADARCA,
                              HOME_VIEW, MAP_OVERLAYS, PRODUCT_LABELS, PRODUCTS,
                              PRODUCT_UNIT_STATE, SETTINGS,
                              SITE_NAME, moment_prefix_table,
                              product_units)
        return {"version": __version__, "profile": SETTINGS.profile,
                "site_name": SITE_NAME, "data_source": DATA_SOURCE,
                "has_radarca": HAS_RADARCA,
                # Whether radar-display's elevations can be offered.
                "has_radar_display": HAS_DISPLAY_SERVERS,
                # Whether frames come off a mount, so the map may load a whole
                # loop ahead. radarca is too slow to be asked for that.
                "has_mount": bool(SETTINGS.backend_root),
                # Whether the Servers page has anything behind it.
                "has_servers": bool(VITALS_SERVERS),
                # Which product the LB3 participation rows belong to. The
                # Products rail reports a short composite there, named with
                # the radars it is missing, instead of reddening those radars.
                "composite_product": COMPOSITE_PRODUCT,
                # {center: [lon, lat], zoom} when the profile wants the map
                # opened somewhere other than MapView's tuned Bay Area view.
                "home_view": HOME_VIEW or None,
                # Which regional overlay toggles the map should offer at all.
                "map_overlays": list(MAP_OVERLAYS),
                # One box applied to every composite this profile publishes,
                # plus whether it is sourced or assumed. Null means the
                # frontend keeps its own per-product table.
                # Per product. A product absent here cannot be placed on the
                # map, so the picker leaves it out rather than offering an
                # option that draws nothing or draws it wrong.
                "comp_extent": COMP_EXTENT or None,
                "comp_extent_provisional": list(COMP_EXTENT_PROVISIONAL),
                # Only when the profile renames the products — otherwise the
                # frontend's own picker table already knows them.
                "products": ([{"id": p, "label": PRODUCT_LABELS.get(p, p)}
                              for p in PRODUCTS] if PRODUCT_LABELS else None),
                # Radar id to {moment label: published prefix}, resolved here
                # rather than in the frontend. The map's color ramps are keyed
                # by the prefix, since that is what the colorbars on disk were
                # measured under, and the rule has a per-radar exception (the
                # C-band's PhiDP). A second copy of it in TypeScript is the
                # bug this project keeps finding.
                "moment_prefixes": moment_prefix_table(),
                # Per product, the units it can be shown in, canonical
                # first, and where each one comes from. Only products with
                # a real second unit appear, so a product absent here gets
                # no unit control at all.
                #
                # The state matters because three of AQPI's six no longer
                # publish millimeter frames, and the old ones look exactly
                # like current ones. It tells the console to convert the
                # inch frames for those.
                "product_units": {
                    pid: {"units": product_units(pid),
                          "state": PRODUCT_UNIT_STATE.get(pid, {})}
                    for pid in PRODUCTS if product_units(pid)}}
    app.include_router(version_router)

    app.include_router(status_routes.router)
    app.include_router(checks_routes.router)
    app.include_router(alarms_routes.router)
    app.include_router(silences_routes.router)
    app.include_router(history_routes.router)
    app.include_router(cosmos_skill_routes.router)
    app.include_router(cameras_routes.router)
    app.include_router(radars_routes.router)
    app.include_router(upstream_routes.router)
    app.include_router(debug_routes.router)
    app.include_router(auth_routes.router)
    app.include_router(admin_routes.router)
    app.include_router(users_routes.router)
    app.include_router(users_routes.public_router)
    app.include_router(ack_routes.public_router)
    app.include_router(push_routes.router)
    app.include_router(digest_routes.router)
    app.include_router(digest_routes.admin_router)
    if VITALS_SERVERS:
        app.include_router(vitals_routes.router)
        app.include_router(vitals_routes.signed_in)
    app.include_router(ws_router)

    @app.get("/")
    async def root():
        return {"name": "Sentinel", "version": "0.1.0",
                "checks": len(CHECKS), "stages": sorted(all_stages())}

    return app
