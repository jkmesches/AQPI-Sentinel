"""A deployment with radarca turned off: its checks, pages, report, emails, and alarms.

Run with:

    python -m pytest validation_tests/test_radarca_off.py

The settings are read when the backend is imported, so the registry is tested in child processes.
The rest runs here, with the setting patched where each module reads it.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: E402, F401  path set up above, and it must precede the routes
from backend import digest, fs_products  # noqa: E402  path set up above
from backend.alarms import engine as engine_module  # noqa: E402  path set up above
from backend.alarms.sinks import email as email_sink  # noqa: E402  path set up above
from backend.api.routes import digest as digest_routes  # noqa: E402  path set up above
from backend.api.routes import upstream  # noqa: E402  path set up above
from backend.frame_images import SizedLru  # noqa: E402  path set up above

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
CHILD_TIMEOUT_S = 50
SITE_CHECKS = {"layer0.origin.alive", "layer0.website.public", "layer0.tls.cert"}
MOUNTS = {"SENTINEL_BACKEND_ROOT": "/nonexistent", "SENTINEL_SSCB_ROOT": "/nonexistent-sscb"}

PROBE = """
import asyncio, json
import dotenv
dotenv.load_dotenv = lambda *a, **k: False  # a developer's own .env would add settings
import backend.checks, backend.prewarm
from backend.api.app import create_app
from backend.api.routes.checks import list_checks
from backend import config, digest, registry
from backend.checks.layer0_episode import reads_radarca
version = next(r for r in create_app().routes if getattr(r, "path", "") == "/api/version")
print("@@" + json.dumps({
    "checks": {c.id: [*c.depends_on, *c.alarm_only_depends_on] for c in registry.CHECKS.values()},
    "radarca": [c.id for c in registry.CHECKS.values() if reads_radarca(c)],
    "declined": sorted(registry.DECLINED),
    "default_source": digest.DEFAULTS["default_source"],
    "version": asyncio.run(version.endpoint()),
    "hideable": [c["id"] for c in asyncio.run(list_checks()) if c["reads_radarca"]],
}))
"""


def child(**env: str) -> subprocess.CompletedProcess[str]:
    """Import the app in a new process with these settings and no others."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SENTINEL_")}
    clean["SENTINEL_DB_URL"] = "postgresql://unused/unused"
    return subprocess.run(  # noqa: S603  fixed argument list, no shell
        [sys.executable, "-c", PROBE],
        cwd=ROOT,
        env={**clean, **env},
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT_S,
        check=False,
    )


def deployment(**env: str) -> dict[str, Any]:
    """Return what a deployment with these settings registers and reports."""
    done = child(**env)
    assert done.returncode == 0, done.stderr
    line = next(x for x in done.stdout.splitlines() if x.startswith("@@"))
    return cast("dict[str, Any]", json.loads(line[2:]))


@pytest.fixture(scope="module")
def on() -> dict[str, Any]:
    """Return AQPI with the archive mounted, as it is by default."""
    return deployment(**MOUNTS)


@pytest.fixture(scope="module")
def off() -> dict[str, Any]:
    """Return the same deployment with radarca turned off."""
    return deployment(**MOUNTS, SENTINEL_RADARCA_ENABLED="0")


# --- The registry ---------------------------------------------------------------------------


def test_only_the_site_checks_read_radarca(off: dict[str, Any]) -> None:
    """Nothing that judges a product or a radar asks radarca."""
    assert set(off["radarca"]) == SITE_CHECKS


def test_turning_it_off_removes_radarca_checks_and_no_others(
    on: dict[str, Any], off: dict[str, Any]
) -> None:
    """The checks that read the archive, the network, and the host are unchanged."""
    removed = set(on["checks"]) - set(off["checks"])
    expected = (set(on["radarca"]) | {"layer0.origin.episode"}) - SITE_CHECKS
    assert removed == expected
    assert set(off["checks"]) <= set(on["checks"])
    assert set(off["declined"]) == removed
    assert "layer0.net.radardisplay_tls" in off["checks"]


def test_no_check_waits_on_a_removed_one(off: dict[str, Any]) -> None:
    """A dependency on a check that never runs would hold or excuse an alarm."""
    waits = {c: d for c, deps in off["checks"].items() for d in deps if d not in off["checks"]}
    assert waits == {}


def test_the_default_changes_nothing(on: dict[str, Any]) -> None:
    """A deployment that doesn't set it still reads radarca."""
    assert on["declined"] == []
    assert on["version"]["has_radarca"] is True
    assert on["default_source"] == {"radar": "frontend", "product": "frontend"}


def test_the_pages_are_told(off: dict[str, Any]) -> None:
    """The map keeps its tilts, and the data source no longer names radarca."""
    assert off["version"]["has_radarca"] is False
    assert off["version"]["has_radar_display"] is True
    assert off["version"]["data_source"] == "Archive"
    assert off["default_source"] == {"radar": "backend", "product": "backend"}


def test_the_pages_offer_to_hide_radarca_only_while_it_is_read(
    on: dict[str, Any], off: dict[str, Any]
) -> None:
    """A saved "hide RadarCA" would otherwise hide the site checks with no checkbox to undo it."""
    assert set(on["hideable"]) == set(on["radarca"])
    assert off["hideable"] == []


def test_xqpi_is_unchanged_by_the_setting() -> None:
    """XQPI has no radarca, so the setting means nothing there."""
    plain = deployment(**MOUNTS, SENTINEL_PROFILE="xqpi")
    unset = deployment(**MOUNTS, SENTINEL_PROFILE="xqpi", SENTINEL_RADARCA_ENABLED="0")
    assert unset == plain
    assert plain["version"]["has_radar_display"] is False
    assert not SITE_CHECKS & set(plain["checks"])


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"SENTINEL_RADARCA_ENABLED": "0"}, "needs SENTINEL_BACKEND_ROOT"),
        ({**MOUNTS, "SENTINEL_RADARCA_ENABLED": "of"}, "must be 1 or 0, got 'of'"),
    ],
    ids=["no mount", "typo"],
)
def test_a_setting_that_cannot_work_stops_the_start(env: dict[str, str], message: str) -> None:
    """Without the archive there would be no source at all, and a typo isn't a choice."""
    done = child(**env)
    assert done.returncode != 0
    assert message in done.stderr


# --- The image routes -----------------------------------------------------------------------


class Web:
    """An HTTP client that records each request and answers with an error."""

    def __init__(self) -> None:
        """Start with no requests."""
        self.urls: list[str] = []

    async def get(self, url: str, **_: object) -> SimpleNamespace:
        """Record the request."""
        self.urls.append(url)
        return SimpleNamespace(status_code=500, content=b"", headers={})


def png() -> bytes:
    """Return a 2x2 picture with one visible pixel."""
    image = Image.new("RGBA", (2, 2), (0, 0, 0, 0))
    image.putpixel((0, 0), (200, 40, 40, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Web:
    """Clear the routes' caches and return the client their requests would use."""
    for cache in ("_INFLIGHT", "_NEG_CACHE", "_PD_CACHE"):
        monkeypatch.setattr(upstream, cache, {})
    for cache in ("_IMAGE_CACHE", "_activity_cache"):
        monkeypatch.setattr(upstream, cache, SizedLru(1_000_000))
    return Web()


def request(web: Web) -> Any:
    """Return a request to an app without a database."""
    state = SimpleNamespace(context=SimpleNamespace(http=web), store=None)
    return SimpleNamespace(app=SimpleNamespace(state=state))


def test_a_missing_picture_is_not_asked_of_radarca(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A picture that isn't in the archive is a 404."""
    monkeypatch.setattr(upstream, "HAS_RADARCA", False)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(upstream.image_by_source("rain15min/images/in/x.png", request(web)))
    assert caught.value.status_code == 404
    assert web.urls == []


def test_a_missing_picture_does_not_fail_the_maps_own_request(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requests for one frame share a fetch, so the one that can't fetch must not start it."""

    async def read(*_: object) -> fs_products.FsResponse:
        return fs_products.FsResponse(200, png())

    source = "rain15min/images/in/x.png"
    monkeypatch.setattr(upstream, "HAS_RADARCA", False)
    app = request(web).app

    async def both() -> list[object]:
        return await asyncio.gather(
            upstream.image_by_source(source, request(web)),
            upstream._serve_source(app, app.state.context, source, fetcher=read),
            return_exceptions=True,
        )

    missing, frame = asyncio.run(both())
    assert isinstance(missing, HTTPException)
    assert cast("tuple[bytes, str, str]", frame)[0] == png()


def test_the_gauge_list_without_its_file_is_a_404(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It isn't an upstream failure, since nothing was asked."""
    monkeypatch.setattr(upstream, "HAS_RADARCA", False)
    monkeypatch.setattr(upstream, "_SITES_CACHE", [None])
    monkeypatch.setattr(upstream, "_GAUGES_CACHE", [])
    with pytest.raises(HTTPException) as caught:
        asyncio.run(upstream.stream_gauges(request(web)))
    assert caught.value.status_code == 404
    assert web.urls == []


def test_a_failed_read_is_tried_again_for_the_activity_chart(web: Web) -> None:
    """One slow read would otherwise leave the frame at zero until a restart."""
    answers = [fs_products.FsResponse(404), fs_products.FsResponse(200, png())]

    async def read() -> fs_products.FsResponse:
        return answers.pop(0)

    app = request(web).app

    async def twice() -> list[float]:
        first = await upstream._activity_for(app, app.state.context, "a/b.png", read)
        upstream._NEG_CACHE.clear()
        return [first, await upstream._activity_for(app, app.state.context, "a/b.png", read)]

    assert asyncio.run(twice()) == [0.0, 0.25]


@pytest.mark.parametrize("reads_radarca", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("query", [{"product_id": "comp_ref"}, {"radar": "XEBY"}], ids=str)
def test_the_activity_chart_reads_the_mount(
    web: Web, monkeypatch: pytest.MonkeyPatch, query: dict[str, str], reads_radarca: bool
) -> None:
    """The map's own frame request shares the chart's fetch, so neither may wait on radarca."""

    async def steps(_product: str) -> list[dict[str, str]]:
        return [{"imageName": "a.png", "timestamp": "2027-01-01T12:00:00"}]

    async def frames(_radar: str, _moment: str) -> list[tuple[datetime, str]]:
        return [(NOW, "ebay_CorrReflectivity_20270101-1200.png")]

    async def read(*_: object) -> fs_products.FsResponse:
        return fs_products.FsResponse(200, png())

    monkeypatch.setattr(upstream, "HAS_RADARCA", reads_radarca)
    monkeypatch.setattr(fs_products, "available", lambda: True)
    monkeypatch.setattr(fs_products, "read_steps", steps)
    monkeypatch.setattr(fs_products, "list_moment_frames", frames)
    monkeypatch.setattr(fs_products, "read_image", read)
    monkeypatch.setattr(fs_products, "read_moment_image", read)

    got = asyncio.run(upstream.step_activity(request(web), **query))
    assert [s["activity"] for s in cast("list[dict[str, float]]", got["steps"])] == [0.25]
    assert web.urls == []


# --- The daily report -----------------------------------------------------------------------

SAVED = {
    "recipients": ["ops@example.edu"],
    "default_source": {"radar": "frontend", "product": "combined"},
    "subjects": {"radar:XEBY": {"source": "combined"}, "radar:XSCW": {"show": False}},
}


def test_saved_sources_fall_back_to_the_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """A row saved with radarca as its source would have no data."""
    monkeypatch.setattr(digest, "HAS_RADARCA", False)
    for kind, key in (("radar", "XEBY"), ("radar", "XSCW"), ("product", "comp_ref")):
        assert digest.subject_source(SAVED, kind, key) == "backend"
    shown = digest.usable_config(SAVED)
    assert shown["recipients"] == ["ops@example.edu"]
    assert shown["subjects"] == {"radar:XSCW": {"show": False}}
    assert SAVED["default_source"] == {"radar": "frontend", "product": "combined"}
    assert digest.offered_sources() == ("backend",)


def test_saved_sources_hold_while_radarca_is_read() -> None:
    """The choices apply as saved."""
    assert digest.subject_source(SAVED, "radar", "XEBY") == "combined"
    assert digest.subject_source(SAVED, "radar", "XSCR") == "frontend"
    assert digest.subject_source(SAVED, "product", "comp_ref") == "combined"


def test_a_damaged_setting_does_not_stop_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """An entry without settings counts as none."""
    monkeypatch.setattr(digest, "HAS_RADARCA", False)
    cfg = {**SAVED, "subjects": {"radar:XEBY": None, "radar:XSCW": {"show": False}}}
    assert digest.usable_config(cfg)["subjects"] == {"radar:XSCW": {"show": False}}


def test_the_admin_page_is_given_the_usable_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """It would otherwise offer a signal without data."""

    async def saved(_pool: object) -> dict[str, Any]:
        return dict(SAVED)

    monkeypatch.setattr(digest, "HAS_RADARCA", False)
    monkeypatch.setattr(digest_routes, "load_config", saved)
    app = SimpleNamespace(state=SimpleNamespace(store=SimpleNamespace(pool=None)))
    asked = cast("Any", SimpleNamespace(app=app))
    page = asyncio.run(digest_routes.subjects(asked, {}))
    assert page["sources"] == ["backend"]
    config = asyncio.run(digest_routes.get_config(asked, {}))
    for shown in (page, config):
        assert shown["default_source"] == {"radar": "backend", "product": "backend"}
        assert shown["subjects"] == {"radar:XSCW": {"show": False}}


@pytest.mark.parametrize(
    ("source", "radar", "product"),
    [
        ("frontend", "layer2.radar.XEBY", "layer1.product.comp_ref"),
        ("backend", "layer2.backend.XEBY", "layer1.backend.comp_ref"),
        ("combined", "layer2.radar.XEBY", "layer1.product.comp_ref"),
    ],
)
def test_each_row_links_to_the_check_it_came_from(source: str, radar: str, product: str) -> None:
    """Another check's history would contradict the row, or be empty."""

    def row(kind: str, key: str) -> dict[str, Any]:
        bins = [{"avail": 50.0, "n": 2, "n_pass": 1, "n_fail": 1}] * 8
        return {
            "kind": kind,
            "key": key,
            "name": key,
            "source": source,
            "buckets": bins,
            "availability": 50.0,
            "description": "offline 12h",
        }

    data = {
        "since": "2026-12-31T13:00:00+00:00",
        "until": "2027-01-01T13:00:00+00:00",
        "window_label": "Fri 1 Jan 06:00 MST",
        "radars": [row("radar", "XEBY")],
        "products": [row("product", "comp_ref")],
        "runs": 4,
        "excluded": 0,
        "conclusive_pct": 100.0,
    }
    for body in (
        digest.render_text(data, "https://s.example"),
        digest.render_html(data, "https://s.example"),
    ):
        linked = set(re.findall(r"check_id=([\w.]+)", body))
        assert linked == {radar, product}


# --- The alert emails ----------------------------------------------------------------------


def links(check_id: str, status: str) -> list[str]:
    """Return the links an alarm's email offers."""
    alarm = {
        "check_id": check_id,
        "target": "x",
        "payload": {"status_at_open": status, "result_payload": {"source": "a/b.png"}},
    }
    return [url for _, url in email_sink._build_ctx(alarm, SimpleNamespace(), 0)["verify_urls"]]


@pytest.mark.parametrize("status", ["fail", "error"])
@pytest.mark.parametrize("check_id", ["layer4.xband.XEBY", "layer3.composite.XEBY"])
def test_an_archive_alarm_has_no_radarca_link(
    monkeypatch: pytest.MonkeyPatch, check_id: str, status: str
) -> None:
    """The reader can't check an archive reading on radarca."""
    monkeypatch.setattr(email_sink, "HAS_RADARCA", False)
    assert links(check_id, status) == []


@pytest.mark.parametrize("status", ["fail", "error"])
def test_an_alarm_about_radarca_links_to_it(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    """The site checks stay, and so does the way to confirm them."""
    monkeypatch.setattr(email_sink, "HAS_RADARCA", False)
    assert links("layer0.origin.alive", status)


def test_an_image_alarm_links_to_radarca_while_it_is_read() -> None:
    """The reader can open the same frame there."""
    assert links("layer4.xband.XEBY", "fail")[0].endswith("/api/imageData?file=a/b.png")
    assert len(links("layer4.xband.XEBY", "error")) == 2


@pytest.mark.parametrize(
    ("check_id", "blames_the_mount"),
    [
        ("layer1.backend.comp_ref", True),
        ("layer4.xband.XEBY", True),
        ("layer0.self.backup", False),
        ("layer0.net.radardisplay_tls", False),
        ("layer0.radome.status", False),
        ("servers.vitals.1", False),
        ("layer0.origin.alive", False),
    ],
)
def test_only_an_archive_error_blames_the_mount(
    monkeypatch: pytest.MonkeyPatch, check_id: str, blames_the_mount: bool
) -> None:
    """The reader would check the wrong thing."""
    monkeypatch.setattr(email_sink, "HAS_RADARCA", False)
    alarm = {"check_id": check_id, "target": "x", "payload": {"status_at_open": "error"}}
    what = email_sink._build_ctx(alarm, SimpleNamespace(), 0)["what"]
    assert ("mount" in what) is blames_the_mount


@pytest.mark.parametrize("name", ["default.html", "default.txt"])
def test_the_email_names_this_deployment(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A second deployment's alert must not arrive under the first one's name."""
    monkeypatch.setattr(email_sink, "SITE_NAME", "Test Sentinel")
    monkeypatch.setattr(email_sink, "DATA_SOURCE", "Test Archive")
    alarm = {"check_id": "layer1.backend.x", "target": "x", "payload": {"status_at_open": "fail"}}
    body = email_sink._env.get_template(name).render(
        **email_sink._build_ctx(alarm, SimpleNamespace(), 0)
    )
    assert "Test Sentinel" in body
    assert "AQPI SENTINEL" not in body.upper()
    assert ("Test Archive" in body) is (name == "default.html")


def test_a_processing_alarm_never_links_to_the_page() -> None:
    """Only the overlay check reads radarca's page, though others share its prefix."""
    assert links("layer3.composite.XEBY", "fail") == []
    assert links("layer3.overlay.default_product", "fail")


# --- Alarms left open ----------------------------------------------------------------------


class Alarms:
    """The store's alarm calls, over a list of open ones."""

    def __init__(self, *check_ids: str, broken: bool = False) -> None:
        """Open one alarm per check."""
        self.open = [{"id": n, "check_id": c} for n, c in enumerate(check_ids)]
        self.broken = broken

    async def list_open_alarms(self) -> list[dict[str, Any]]:
        """Return the open alarms, or fail as a lost database does."""
        if self.broken:
            raise OSError("connection lost")
        return list(self.open)

    async def close_alarm(self, alarm_id: int, when: datetime) -> None:
        """Close one."""
        assert when.tzinfo is not None
        self.open = [a for a in self.open if a["id"] != alarm_id]


def close_declined(store: Alarms) -> None:
    """Run the engine's cleanup on a store."""
    engine = engine_module.AlarmEngine(store)
    asyncio.run(engine._close_declined())


def test_the_engine_closes_them_when_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cleanup runs before the first tick could send a reminder."""
    monkeypatch.setattr(engine_module, "DECLINED", {"layer2.radar.XEBY": "layer2_radar"})
    store = Alarms("layer2.radar.XEBY")
    left_at_first_tick: list[int] = []

    async def run() -> None:
        engine = engine_module.AlarmEngine(store)

        async def nothing() -> None:
            return None

        async def tick() -> None:
            left_at_first_tick.append(len(store.open))

        monkeypatch.setattr(engine, "_seed_trials", nothing)
        monkeypatch.setattr(engine, "run", tick)
        await engine.start()
        await asyncio.sleep(0)
        await engine.stop()

    asyncio.run(run())
    assert left_at_first_tick == [0]


def test_alarms_of_removed_checks_are_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No later pass could close them, and they would repeat for good."""
    monkeypatch.setattr(engine_module, "DECLINED", {"layer2.radar.XEBY": "layer2_radar"})
    store = Alarms(
        "layer2.radar.XEBY", "layer2.backend.XEBY", "layer2.radar.XEBY", "layer9.unknown"
    )
    close_declined(store)
    assert [a["check_id"] for a in store.open] == ["layer2.backend.XEBY", "layer9.unknown"]


def test_a_lost_database_delays_the_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The start goes on, and a later tick closes the alarms, once."""
    monkeypatch.setattr(engine_module, "DECLINED", {"layer2.radar.XEBY": "layer2_radar"})
    store = Alarms("layer2.radar.XEBY", broken=True)
    engine = engine_module.AlarmEngine(store)
    asyncio.run(engine._close_declined())
    assert len(store.open) == 1

    async def nothing(_now: datetime) -> None:
        return None

    monkeypatch.setattr(engine, "_close_stale_acked", nothing)
    store.broken = False
    asyncio.run(engine._tick())
    assert store.open == []
    store.broken = True
    asyncio.run(engine._close_declined())
    assert engine._declined_closed
