#!/usr/bin/env python3
"""The stream gauges in a real page: their colors, their key, their names, and their chart.

The modules have tests of their own in ``validation_tests/js``. What those can't see is whether
MapView calls them: that a name leaves with the pointer and stays away from the popup and the tools,
that a tap shows none, and that the colors keep up with a page left open.

The gauge list and the flow are made up here, so the run doesn't depend on the weather. The rest of
the page comes from the deployment.

Usage
-----
::

    python validation_tests/visual/shoot_gauges.py OUTDIR [--base URL]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    from playwright.async_api import Browser, Page, Route, async_playwright
except ImportError:  # pragma: no cover - environment check
    print(
        "playwright is not installed: pip install playwright && playwright install chromium",
        file=sys.stderr,
    )
    raise SystemExit(2) from None

DEFAULT_BASE = os.environ.get("SENTINEL_VISUAL_BASE", "http://localhost:5173")
SIZE = {"width": 1400, "height": 900}
LOAD_TIMEOUT_MS = 60_000
SETTLE_MS = 400
HOUR = timedelta(hours=1)
# The first gauge is at the center of the map, where the pointer finds it.
CENTER = {"lng": -122.3, "lat": 38.36, "zoom": 11.4, "bearing": 0, "pitch": 0}
CLASSES = ("much_above", "above", "normal", "below", "much_below")
NAME = "Made Up River at Center"
PREFS = {
    "v": 1, "composite": "none", "activeRadars": [], "panelOpen": True, "streamGauges": True,
    "camera": CENTER,
}  # fmt: skip
# The page's clock can be moved, since its list is fetched again after five minutes.
SHIFT_JS = """
  const real = Date.now;
  window.__shift = 0;
  Date.now = () => real() + window.__shift;
"""
DRAWN_JS = """
  () => {
    const shown = window.__sentinelProbe && window.__sentinelProbe();
    return !!(shown && shown.layers['stream-gauge-marker']);
  }
"""


def sites() -> list[dict[str, object]]:
    """List one gauge of each class, and one without."""
    found: list[dict[str, object]] = [
        {
            "comid": str(n), "site_no": f"1{n}", "lat": CENTER["lat"],
            "lon": CENTER["lng"] + 0.02 * n, "status": "R", "kind": "river", "tidal": False,
            "name": NAME if n == 0 else f"Gauge {n}", "flow_class": level, "percentile": 92,
            "percentile_bound": "", "flow_day": "01-01",
        }
        for n, level in enumerate(CLASSES)
    ]  # fmt: skip
    plain = {"comid": "9", "site_no": "19", "lat": 38.4, "lon": -122.3, "status": "B"}
    return [*found, {**plain, "name": "Quiet Creek", "kind": "river", "tidal": False}]


def flow(kind: str, ts: str) -> dict[str, object]:
    """Answer a request for a gauge's flow, with a run that starts at the hour asked for."""
    hour = datetime.strptime(ts, "%Y%m%d_%H").replace(tzinfo=UTC)
    first, count = (hour - 24 * HOUR, 25) if kind == "observed" else (hour + HOUR, 18)
    hours = [first + n * HOUR for n in range(count)]
    least = 9 if kind == "observed" else 5
    return {
        "headers": ["COMID", *(f"{t:%Y-%m-%d-%H%M}" for t in hours)],
        "values": ["0", *(str(least + n % 7) for n in range(count))],
        "status": "ok",
        "init_hour": ts,
    }


class Console:
    """One page with the gauges on, and what the run found wrong with it."""

    def __init__(self, page: Page, problems: list[str]) -> None:
        """Keep the page, and where to write what is wrong."""
        self.page = page
        self.problems = problems
        self.lists = 0
        self.reply: object = {"sites": sites()}
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))

    def expect(self, good: bool, problem: str) -> None:  # noqa: FBT001  reads as an assertion
        """Note a problem."""
        if not good:
            self.problems.append(problem)

    async def _serve(self, route: Route) -> None:
        parts = urlsplit(route.request.url)
        if parts.path.endswith("stream_gauges"):
            self.lists += 1
            await route.fulfill(json=self.reply)
        else:
            query = parse_qs(parts.query)
            await route.fulfill(json=flow(query["kind"][0], query["ts"][0]))

    async def open(self, base: str, theme: str) -> None:
        """Load the map, and wait until the gauges are on it."""
        stored = {"sentinel-theme": theme, "sentinel-map-prefs": json.dumps(PREFS)}
        for key, value in stored.items():
            await self.page.add_init_script(f"localStorage.setItem('{key}', {json.dumps(value)});")
        await self.page.add_init_script(SHIFT_JS)
        await self.page.route("**/api/upstream/stream_*", self._serve)
        _ = await self.page.goto(f"{base}/?diag=probe", timeout=LOAD_TIMEOUT_MS)
        _ = await self.page.wait_for_function(DRAWN_JS, timeout=LOAD_TIMEOUT_MS)
        await self.page.wait_for_timeout(3000)

    async def center(self) -> tuple[float, float]:
        """Return where the first gauge is on the screen."""
        box = await self.page.locator("canvas.maplibregl-canvas").bounding_box()
        if box is None:
            raise RuntimeError("the map has no canvas")
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    async def names(self) -> list[str]:
        """Return the names that show beside the pointer."""
        await self.page.wait_for_timeout(SETTLE_MS)
        names: list[str] = await self.page.locator(".gauge-name").all_inner_texts()
        return names

    async def point(self) -> list[str]:
        """Move the pointer onto the first gauge from outside, and return the names."""
        x, y = await self.center()
        await self.page.mouse.move(x - 120, y - 90)
        await self.page.mouse.move(x, y, steps=5)
        return await self.names()

    async def later(self, minutes: int, reply: object) -> None:
        """Let time pass, and give the page a reason to look at its list."""
        self.reply = reply
        _ = await self.page.evaluate("(ms) => { window.__shift += ms; }", minutes * 60_000)
        _ = await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await self.page.wait_for_timeout(1500)


async def check_name(console: Console) -> None:
    """The name comes and goes with the pointer, and gives way to the tools."""
    page = console.page
    shown = await console.point()
    console.expect(shown == [NAME], f"over a gauge the names were {shown}")
    x, y = await console.center()
    await page.mouse.move(x - 120, y - 90, steps=5)
    console.expect(await console.names() == [], "a name stayed after the pointer left")
    for tool in ("Probe", "Measure"):
        button = page.get_by_role("button", name=tool).first
        await button.click()
        console.expect(await console.point() == [], f"a name showed while {tool} was on")
        await button.click()


async def check_chart(console: Console, shot: Path) -> None:
    """A click opens the chart, with the older forecast and the class in words."""
    page = console.page
    _ = await console.point()
    await page.mouse.click(*await console.center())
    await page.locator(".gauge-popup .gc-prev").wait_for(timeout=10_000)
    _ = await page.screenshot(path=shot)
    words = await page.locator(".gauge-popup").inner_text()
    for wanted in ("much above normal", "92nd percentile for January 1", "forecast 18 h ago"):
        console.expect(wanted in words, f"the popup doesn't say {wanted!r}")
    x, y = await console.center()
    await page.mouse.move(x + 1, y)
    console.expect(await console.names() == [], "a name showed over its own open popup")
    await page.locator(".gauge-popup").locator("xpath=../button").click()


async def check_refresh(console: Console) -> None:
    """The colors keep up, outlast a bad reply, and go after an hour of them."""
    key = console.page.locator("[data-flow-key]")
    console.expect(await key.locator("svg").count() == len(CLASSES), "the key isn't complete")
    await console.later(4, {"sites": sites()})
    console.expect(console.lists == 1, f"{console.lists} lists were fetched in four minutes")
    await console.later(2, {"detail": "busy"})
    console.expect(console.lists == 2, "the list wasn't fetched again after five minutes")
    console.expect(await key.count() == 1, "a bad reply took the colors away")
    await console.later(61, {"detail": "busy"})
    console.expect(await key.count() == 0, "the colors of an hour ago stayed")
    await console.later(6, {"sites": sites()})
    console.expect(await key.count() == 1, "the colors didn't come back")


async def check_switch(console: Console) -> None:
    """Turned off from the keyboard, the layer takes the name and the key along."""
    _ = await console.point()
    await console.page.locator("[data-hydrology=stream_gauges]").focus()
    await console.page.keyboard.press("Enter")
    console.expect(await console.names() == [], "a name stayed after its layer was turned off")
    left = await console.page.locator("[data-flow-key]").count()
    console.expect(left == 0, "the key stayed after its layer was turned off")


async def check_touch(browser: Browser, base: str, problems: list[str]) -> None:
    """A tap opens the popup and shows no name."""
    context = await browser.new_context(viewport=SIZE, has_touch=True)
    console = Console(await context.new_page(), problems)
    await console.open(base, "dark")
    await console.page.touchscreen.tap(*await console.center())
    console.expect(await console.names() == [], "a tap showed a name")
    opened = await console.page.locator(".gauge-popup").count()
    console.expect(opened == 1, "a tap didn't open the popup")
    await context.close()


async def run(base: str, out: Path) -> list[str]:
    """Drive the page in both themes, and return what was wrong."""
    problems: list[str] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            args=["--enable-webgl", "--ignore-gpu-blocklist"]
        )
        for theme in ("dark", "light"):
            context = await browser.new_context(viewport=SIZE)
            console = Console(await context.new_page(), problems)
            await console.open(base, theme)
            _ = await console.page.screenshot(path=out / f"gauges-{theme}.png")
            await check_name(console)
            await check_chart(console, out / f"gauges-chart-{theme}.png")
            await check_refresh(console)
            await check_switch(console)
            await context.close()
        await check_touch(browser, base, problems)
        await browser.close()
    return problems


def main() -> int:
    """Run the checks, and return the exit status."""
    parser = argparse.ArgumentParser(description="Check the map's stream gauges in a browser.")
    _ = parser.add_argument("outdir", type=Path)
    _ = parser.add_argument("--base", default=DEFAULT_BASE)
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    problems = asyncio.run(run(args.base.rstrip("/"), args.outdir))
    print(json.dumps({"problems": problems}, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
