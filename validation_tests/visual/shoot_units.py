#!/usr/bin/env python3
"""Millimeters on the map show current rain, and a stale unit says it is stale.

Three of AQPI's rain products have no current millimeter frames, and the old
ones are still served. Asking for them shows rain from 2026-09-30 that looks
as convincing as this hour's, so the console has to request the inch frames
and convert the numbers. This opens each product in millimeters and checks
what the page requested, how old its frame is, and what its legend says.

A unit recorded stale must still warn, on the control and over the map. No
product is in that state now, so the last check rewrites the unit table the
page receives.

Usage
-----
::

    python validation_tests/visual/shoot_units.py OUTDIR [--base URL]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

try:
    from playwright.async_api import Browser, Page, Request, Route, async_playwright
    from playwright.async_api import TimeoutError as PlaywrightTimeout
except ImportError:  # pragma: no cover - environment check
    print(
        "playwright is not installed: pip install playwright && playwright install chromium",
        file=sys.stderr,
    )
    raise SystemExit(2) from None

DEFAULT_BASE = os.environ.get("SENTINEL_VISUAL_BASE", "http://localhost:5173")

LOAD_TIMEOUT_MS = 45_000
SETTLE_MS = 2500
VIEWPORT = {"width": 1600, "height": 1000}

# Product, the unit to show, and the unit whose frames it must be read from.
CONVERTED = (
    ("qpe_15min", "mm", "in"),
    ("qpe_1hr", "mm", "in"),
    ("precip_rate_radar", "mm/h", "in/h"),
)
STALE_PRODUCT = "qpe_1hr"
STALE_UNIT = "mm"
STALE_SINCE = "2026-09-30"

# The products publish every two minutes, and L1 alarms long before this.
MAX_FRAME_AGE = timedelta(hours=2)


async def mark_stale(route: Route) -> None:
    """Answer /api/version with one unit recorded stale.

    Args:
        route: The intercepted request.
    """
    got = await route.fetch()
    version = await got.json()
    version["product_units"][STALE_PRODUCT]["state"][STALE_UNIT] = f"stale:{STALE_SINCE}"
    await route.fulfill(response=got, json=version)


async def inspect(browser: Browser, url: str, picture: Path, *, stale: bool) -> dict[str, Any]:
    """Open one view and read what it requested and what it says.

    Args:
        browser: The running chromium.
        url: The console link to open.
        picture: Where to save the screenshot.
        stale: Whether to serve the table with a stale unit.

    Returns:
        The units requested per route, the frame time and the texts on screen.

    Raises:
        PlaywrightTimeout: If the composite never loads.
    """
    page: Page = await browser.new_page(viewport=VIEWPORT)
    asked: dict[str, set[str]] = {"product_steps": set(), "product_image.png": set()}

    def note(request: Request) -> None:
        parts = urlparse(request.url)
        name = parts.path.rsplit("/", 1)[-1]
        if name in asked:
            asked[name].add(parse_qs(parts.query).get("unit", ["none"])[0])

    page.on("request", note)
    if stale:
        await page.route("**/api/version", mark_stale)
    await page.goto(url, wait_until="load", timeout=LOAD_TIMEOUT_MS)
    await page.wait_for_selector("[data-readout-composite]", timeout=LOAD_TIMEOUT_MS)
    await page.wait_for_timeout(SETTLE_MS)
    seen: dict[str, Any] = await page.evaluate("""() => {
        const text = (s) => document.querySelector(s)?.textContent.trim() ?? null;
        return {
          frame: JSON.parse(document.querySelector('[data-view]').dataset.view).frame,
          legend: text('[data-legend-title]'),
          warning: text('[data-unit-warning]'),
          banner: text('[data-unit-banner]')
        };
      }""")
    await page.screenshot(path=str(picture))
    # The console polls /api/version, so one may be mid-flight here.
    await page.unroute_all(behavior="ignoreErrors")
    await page.close()
    return {**seen, "asked": {k: sorted(v) for k, v in asked.items()}}


def judge_converted(got: dict[str, Any], unit: str, source: str, now: datetime) -> list[str]:
    """Check one product shown in converted millimeters.

    Args:
        got: What `inspect` returned.
        unit: The unit on screen.
        source: The unit whose frames it must be read from.
        now: The current time, UTC.

    Returns:
        One message per defect.
    """
    problems = [
        f"{name} was asked for in {units}, expected {source}"
        for name, units in got["asked"].items()
        if units != [source]
    ]
    if not got["frame"]:
        problems.append("no frame is painted")
    else:
        frame = datetime.fromisoformat(got["frame"][:19]).replace(tzinfo=UTC)
        if now - frame > MAX_FRAME_AGE:
            problems.append(f"the frame on screen is from {frame:%Y-%m-%d %H:%M}Z")
    if f"[{unit}]" not in (got["legend"] or ""):
        problems.append(f"the legend reads {got['legend']!r}, expected [{unit}]")
    problems += [f"it warns: {got[k]!r}" for k in ("warning", "banner") if got[k]]
    return problems


def judge_stale(got: dict[str, Any]) -> list[str]:
    """Check that a unit recorded stale says so in both places.

    Args:
        got: What `inspect` returned.

    Returns:
        One message per defect.
    """
    return [
        f"the {where} reads {got[where]!r} and does not name {STALE_SINCE}"
        for where in ("warning", "banner")
        if STALE_SINCE not in (got[where] or "")
    ]


async def shoot(outdir: Path, base: str) -> int:
    """Check every view and save the pictures and a report.

    Args:
        outdir: Where to write them.
        base: The deployment's origin.

    Returns:
        Process exit status, non-zero when any view is wrong.
    """
    report: dict[str, Any] = {"base": base}
    failed = False
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        views = [(p, u, s, False) for p, u, s in CONVERTED]
        for product, unit, source, stale in [*views, (STALE_PRODUCT, STALE_UNIT, "", True)]:
            name = f"{product}-stale" if stale else product
            url = f"{base.rstrip('/')}/?p={product}&u={quote(unit, safe='')}"
            try:
                got = await inspect(browser, url, outdir / f"unit-{name}.png", stale=stale)
            except PlaywrightTimeout:
                got, problems = {}, ["the composite did not load"]
            else:
                problems = (
                    judge_stale(got)
                    if stale
                    else judge_converted(got, unit, source, datetime.now(UTC))
                )
            report[name] = {**got, "problems": problems}
            failed = failed or bool(problems)
            print(f"{'FAIL' if problems else 'ok  '} {name} in {unit}  {got.get('frame')}")
            for problem in problems:
                print(f"       {problem}")
        await browser.close()
    (outdir / "report.json").write_text(json.dumps(report, indent=1))
    return int(failed)


def main() -> int:
    """Parse arguments and run.

    Returns:
        Process exit status.
    """
    ap = argparse.ArgumentParser(description="check the unit control")
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--base", default=DEFAULT_BASE)
    args = ap.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    return asyncio.run(shoot(args.outdir, args.base))


if __name__ == "__main__":
    sys.exit(main())
