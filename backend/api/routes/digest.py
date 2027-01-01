"""Daily digest — read the report, configure it, send a test copy.

The report is computed in one place (`backend/digest.py`) and rendered from
that one result, so the email, the JSON and any future web view can never
disagree about a number. Recomputing per surface is how two views of the same
morning end up quoting different availabilities.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from ... import digest as _digest
from ...config import SETTINGS
from .auth import require_admin

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/report")
admin_router = APIRouter(prefix="/api/admin/digest")


def _window(since: str | None, until: str | None) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    def _p(v, default):
        if not v:
            return default
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, f"bad timestamp: {v!r}")
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    u = _p(until, now)
    s = _p(since, u - timedelta(hours=24))
    if s >= u:
        raise HTTPException(400, "since must be before until")
    return s, u


async def load_config(pool) -> dict:
    row = await pool.fetchrow("SELECT value FROM settings WHERE key = $1",
                              _digest.SETTINGS_KEY)
    cfg = dict(_digest.DEFAULTS)
    if row and row["value"]:
        val = row["value"]
        if isinstance(val, str):
            # A row written by a version that double-encoded on save. Kept so
            # an existing deployment keeps its recipients across the upgrade
            # instead of silently reverting to the disabled defaults.
            import json
            val = json.loads(val)
        if isinstance(val, dict):
            cfg.update(val)
    return cfg


def _clean_default_source(value) -> dict:
    """Per-kind fallback source. Validated, because an unrecognised value here
    would silently resolve to "frontend" for every subject at once."""
    if value is None:
        return dict(_digest.DEFAULTS["default_source"])
    if not isinstance(value, dict):
        raise HTTPException(400, "default_source must be an object")
    out = dict(_digest.DEFAULTS["default_source"])
    for kind in _digest._FAMILIES:
        if kind not in value:
            continue
        src = value[kind]
        if src not in _digest.SOURCES:
            raise HTTPException(
                400, f"default_source.{kind} must be one of "
                     f"{', '.join(_digest.SOURCES)} — got {src!r}")
        out[kind] = src
    return out


def _clean_subjects(value) -> dict:
    """Per-subject overrides, normalised so the blob holds only DEVIATIONS.

    An entry that merely restates the default is dropped. Storing one for
    every subject the UI rendered would freeze them all against the
    per-kind default: changing "all products from the backend" afterwards
    would appear to do nothing, because every product carries an explicit
    entry saying otherwise. Absence is how a subject follows the default,
    and absence is also how a NEW subject is reported at all — see the
    opt-out reasoning on DEFAULTS["subjects"].
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise HTTPException(400, "subjects must be an object")
    out: dict[str, dict] = {}
    for raw_key, ent in value.items():
        kind, _, key = str(raw_key).partition(":")
        if kind not in _digest._FAMILIES or not key:
            raise HTTPException(
                400, f"bad subject key {raw_key!r} — expected "
                     f"'<{'|'.join(_digest._FAMILIES)}>:<id>'")
        if not isinstance(ent, dict):
            raise HTTPException(400, f"subjects[{raw_key!r}] must be an object")
        clean: dict = {}
        src = ent.get("source")
        if src not in (None, ""):
            if src not in _digest.SOURCES:
                raise HTTPException(
                    400, f"subjects[{raw_key!r}].source must be one of "
                         f"{', '.join(_digest.SOURCES)} — got {src!r}")
            clean["source"] = src
        # Only `false` is worth storing. `show: true` is the default, and a
        # stored `true` is indistinguishable from it while making the blob
        # grow by one entry per subject per save.
        if ent.get("show") is False:
            clean["show"] = False
        if clean:
            out[f"{kind}:{key}"] = clean
    return out


@admin_router.get("/subjects")
async def subjects(request: Request,
                   user: Annotated[dict, Depends(require_admin)]):
    """What the picker offers: every subject this deployment registers, and
    which tiers exist for it.

    From the registry, not from the report window. The picker must be able to
    configure a radar that has not reported yet, and must NOT offer a source
    whose tier is not registered here — CBAND has no LB2 check without
    SENTINEL_SSCB_ROOT, and offering it "backend" would produce a row with no
    data that reads as an outage rather than as a misconfiguration.
    """
    cfg = _digest.usable_config(await load_config(request.app.state.store.pool))
    return {
        "sources":        list(_digest.offered_sources()),
        "default_source": cfg.get("default_source")
                          or dict(_digest.DEFAULTS["default_source"]),
        "subjects":       cfg.get("subjects") or {},
        "radars":         _digest.registry_subjects("radar"),
        "products":       _digest.registry_subjects("product"),
    }


@router.get("/daily")
async def daily(request: Request, since: str | None = None,
                until: str | None = None):
    """The digest as data. Readable without an email, and the thing tests
    assert against — a rendering bug should not be able to hide a data bug."""
    s, u = _window(since, until)
    cfg = await load_config(request.app.state.store.pool)
    return await _digest.compute(
        request.app.state.store.pool, since=s, until=u,
        tz=cfg.get("tz") or "UTC", products=bool(cfg.get("products", True)),
        cfg=cfg,
    )


@admin_router.get("")
async def get_config(
    request: Request,
    user: Annotated[dict[str, Any], Depends(require_admin)],  # noqa: ARG001  auth gate
) -> dict[str, Any]:
    """The stored digest config, plus the title an empty one falls back to.

    Args:
        request: The request, for the connection pool.
        user: The admin the dependency resolved, which gates the route.

    Returns:
        The config as the admin page edits it.
    """
    cfg = _digest.usable_config(await load_config(request.app.state.store.pool))
    # The name an empty title falls back to, so the admin page shows it as
    # the placeholder rather than deriving the profile's name a second time
    # and disagreeing with the mail that goes out.
    cfg["title_default"] = _digest.default_title()
    return cfg


@admin_router.put("")
async def put_config(request: Request,
                     user: Annotated[dict, Depends(require_admin)],
                     body: dict = Body(...)):
    cfg = dict(_digest.DEFAULTS)
    cfg.update(await load_config(request.app.state.store.pool))
    for k in ("enabled", "recipients", "hour", "tz", "products", "title",
              "default_source", "subjects"):
        if k in body:
            cfg[k] = body[k]

    # Validate before saving, not at 07:00 tomorrow. A bad timezone or hour
    # stored quietly would mean the report simply never arrives, and a report
    # that fails silently is worse than one that was never configured.
    try:
        ZoneInfo(str(cfg["tz"]))
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise HTTPException(400, f"unknown timezone: {cfg['tz']!r}")
    try:
        hour = int(cfg["hour"])
    except (TypeError, ValueError):
        raise HTTPException(400, "hour must be a whole number")
    if not 0 <= hour <= 23:
        raise HTTPException(400, "hour must be between 0 and 23")
    cfg["hour"] = hour
    if not isinstance(cfg.get("recipients"), list):
        raise HTTPException(400, "recipients must be a list of addresses")
    cfg["recipients"] = [str(x).strip() for x in cfg["recipients"] if str(x).strip()]
    if cfg.get("enabled") and not cfg["recipients"]:
        raise HTTPException(400, "enable the digest only once it has a recipient")

    # Empty is how a deployment asks for its own name, so an empty title is
    # stored rather than rejected. A newline would split the subject header.
    title = " ".join(str(cfg.get("title") or "").split())
    if len(title) > _digest.TITLE_LIMIT:
        raise HTTPException(
            400, f"title must be {_digest.TITLE_LIMIT} characters or fewer")
    cfg["title"] = title

    cfg["default_source"] = _clean_default_source(cfg.get("default_source"))
    cfg["subjects"] = _clean_subjects(cfg.get("subjects"))

    # Pass the dict, NOT json.dumps(cfg) — the pool installs a jsonb codec, so
    # dumping first stores a jsonb STRING where every other settings row is a
    # jsonb OBJECT. See the same warning in admin.py's put_setting. It reads
    # back fine (load_config below unwraps it), which is why it survived; what
    # it breaks is SQL — `value->>'enabled'` on such a row is NULL, so the row
    # cannot be inspected or queried like its neighbours.
    await request.app.state.store.pool.execute(
        """
        INSERT INTO settings (key, value, updated_at, updated_by)
        VALUES ($1, $2, now(), $3)
        ON CONFLICT (key) DO UPDATE
          SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by
        """,
        _digest.SETTINGS_KEY, cfg, user.get("email", "admin"),
    )
    task = getattr(request.app.state, "digest", None)
    if task is not None:
        task.reload(cfg)
    return cfg


@admin_router.post("/test")
async def send_test(request: Request,
                    user: Annotated[dict, Depends(require_admin)],
                    body: dict = Body(default={})):
    """Send one copy of the current report to ONE address.

    Deliberately not "send to the recipient list": the point of a test is to
    see the thing yourself before the recipients do. Defaults to the
    address of the admin who clicked, and never touches the configured
    recipients even when the digest is enabled.
    """
    pool = request.app.state.store.pool
    to = (body or {}).get("to") or user.get("email")
    if not to:
        raise HTTPException(400, "no recipient — pass 'to'")
    if not isinstance(to, str) or "@" not in to:
        raise HTTPException(400, f"not an email address: {to!r}")

    cfg = await load_config(pool)
    s, u = _window((body or {}).get("since"), (body or {}).get("until"))
    data = await _digest.compute(pool, since=s, until=u,
                                 tz=cfg.get("tz") or "UTC",
                                 products=bool(cfg.get("products", True)),
                                 cfg=cfg)
    title = _digest.report_title(cfg)
    subject = "[TEST] " + _digest.subject_line(data, title)
    text = _digest.render_text(data, SETTINGS.public_url, title)
    html = _digest.render_html(data, SETTINGS.public_url, title=title)

    from ...auth.email import send_transactional
    ok, err = await send_transactional(pool, to=to, subject=subject,
                                       body=text, html=html)
    if not ok:
        raise HTTPException(502, f"send failed: {err}")
    log.info("digest: test report sent to %s by %s", to, user.get("email"))
    return {"sent_to": to, "subject": subject,
            "radars": len(data["radars"]), "products": len(data["products"])}


@admin_router.post("/preview")
async def preview(request: Request,
                  user: Annotated[dict, Depends(require_admin)],
                  body: dict = Body(default={})):
    """Render without sending, so the admin page can show the real thing."""
    cfg = await load_config(request.app.state.store.pool)
    s, u = _window((body or {}).get("since"), (body or {}).get("until"))
    data = await _digest.compute(request.app.state.store.pool, since=s, until=u,
                                 tz=cfg.get("tz") or "UTC",
                                 products=bool(cfg.get("products", True)),
                                 cfg=cfg)
    return {
        "subject": _digest.subject_line(data),
        "text":    _digest.render_text(data, SETTINGS.public_url),
        "html":    _digest.render_html(data, SETTINGS.public_url),
    }
