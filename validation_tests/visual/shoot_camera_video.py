#!/usr/bin/env python3
"""A camera's live video must not leave a blank box on the map.

Chromium without a GPU skips the part of the map it takes to be behind a video,
and gets the place wrong once the popup has moved. ``app.css`` avoids it with a
popup that isn't quite opaque. No page element shows the fault, so this compares
two screenshots, one with the video and one with the video hidden. Outside the
popup they must be the same.

The page is measured once more with the popup fully opaque. If that shows no box
either, this browser doesn't have the fault and the result says nothing.

The video is a test picture that ffmpeg makes, in place of the camera's stream.

Usage
-----
::

    python validation_tests/visual/shoot_camera_video.py OUTDIR [--base URL]
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    from PIL import Image, ImageChops
    from playwright.sync_api import Browser, Page, Route, sync_playwright
except ImportError:  # pragma: no cover - environment check
    print(
        "needs playwright and pillow: pip install playwright pillow && playwright install chromium",
        file=sys.stderr,
    )
    raise SystemExit(2) from None

DEFAULT_BASE = os.environ.get("SENTINEL_VISUAL_BASE", "http://localhost:5173")
VIEWPORT = {"width": 1440, "height": 900}
CAMERA = "hwy 37 at sr 121"
POPUP = ".maplibregl-popup-content"
VIDEO = ".camera-view video"
OPAQUE = ".camera-popup:has(video) { opacity: 1 !important; }"
HIDDEN = f"{VIDEO} {{ visibility: hidden !important; }}"

LOAD_SETTLE_MS = 6000
TYPE_SETTLE_MS = 1500
PAN_SETTLE_MS = 1800
PAINT_SETTLE_MS = 600
# The popup's shadow reaches this far, in pixels.
SHADOW = 14
# The smallest difference in brightness that counts, out of 255.
VISIBLE = 6
# How many differing pixels a box has at least. It was over 4,000 on 2027-01-02.
BOX_PIXELS = 200


def make_stream(folder: Path) -> None:
    """Write a minute of moving test picture as an HLS stream."""
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=15",
            "-t",
            "60",
            "-c:v",
            "libx264",
            "-profile:v",
            "baseline",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "30",
            "-f",
            "hls",
            "-hls_time",
            "4",
            "-hls_list_size",
            "0",
            "-hls_segment_filename",
            str(folder / "s%03d.ts"),
            str(folder / "playlist.m3u8"),
        ],
        check=True,
        timeout=60,
    )


def open_video(browser: Browser, base: str, stream: Path, css: str) -> Page:
    """Open the camera's popup through the search box, and wait until its video plays."""
    page = browser.new_context(viewport=VIEWPORT, ignore_https_errors=True).new_page()

    def serve(route: Route) -> None:
        name = Path(route.request.url.split("?")[0]).name
        kind = "application/vnd.apple.mpegurl" if name.endswith("m3u8") else "video/mp2t"
        route.fulfill(
            body=(stream / name).read_bytes(),
            content_type=kind,
            headers={"access-control-allow-origin": "*"},
        )

    page.route("https://wzmedia.dot.ca.gov/**", serve)
    page.goto(f"{base}/?o=cameras&p=none&c=-122.3,37.8,9")
    page.wait_for_timeout(LOAD_SETTLE_MS)
    if css:
        page.add_style_tag(content=css)
    search = page.locator("[data-place-search]")
    search.fill(CAMERA)
    page.wait_for_timeout(TYPE_SETTLE_MS)
    search.press("Enter")
    page.wait_for_function(
        "(q) => { const v = document.querySelector(q);"
        " return v && !v.hidden && v.currentTime > 0.5; }",
        arg=VIDEO,
        timeout=20_000,
    )
    return page


def shoot(page: Page) -> Image.Image:
    """Take a screenshot."""
    return Image.open(io.BytesIO(page.screenshot())).convert("RGB")


def box_pixels(page: Page, out: Path) -> int:
    """Count the pixels of the map that change when the video is hidden.

    Args:
        page: The page with the playing video.
        out: Where the picture with the video goes.

    Returns:
        The differing pixels outside the popup.

    Raises:
        RuntimeError: If the popup or the map is gone.
    """
    with_video = shoot(page)
    with_video.save(out)
    page.evaluate(
        "(css) => { const s = document.createElement('style'); s.id = 'hide-video';"
        " s.textContent = css; document.head.append(s); }",
        HIDDEN,
    )
    page.wait_for_timeout(PAINT_SETTLE_MS)
    without = shoot(page)
    page.evaluate("() => document.getElementById('hide-video').remove()")
    popup = page.locator(POPUP).bounding_box()
    room = page.locator(".maplibregl-canvas").first.bounding_box()
    if popup is None or room is None:
        raise RuntimeError("the popup or the map is gone")
    changed = (
        ImageChops.difference(with_video, without)
        .convert("L")
        .point(lambda v: 255 if v > VISIBLE else 0)
    )
    changed.paste(
        0,
        (
            max(0, int(popup["x"]) - SHADOW),
            max(0, int(popup["y"]) - SHADOW),
            int(popup["x"] + popup["width"]) + SHADOW,
            int(popup["y"] + popup["height"]) + SHADOW,
        ),
    )
    on_map = changed.crop(
        (
            int(room["x"]),
            int(room["y"]),
            int(room["x"] + room["width"]),
            int(room["y"] + room["height"]),
        )
    )
    return on_map.histogram()[255]


def worst_box(page: Page, out: Path) -> int:
    """Measure as opened and after two drags of the map, and give the largest count."""
    counts = []
    for step in range(3):
        if step:
            page.mouse.move(1000, 600)
            page.mouse.down()
            page.mouse.move(1000 - 25 * step, 600 - 12 * step, steps=4)
            page.mouse.up()
        page.wait_for_timeout(PAN_SETTLE_MS)
        counts.append(box_pixels(page, out.with_name(f"{out.stem}-{step}.png")))
    return max(counts)


def main() -> int:
    """Measure the page as it is and with an opaque popup.

    Returns:
        0 if the page is whole, 1 if it has a box, and 2 if this browser can't show one.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("outdir", type=Path)
    parser.add_argument("--base", default=DEFAULT_BASE)
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as playwright:
        make_stream(Path(folder))
        browser = playwright.chromium.launch()
        counts = {
            name: worst_box(
                open_video(browser, args.base, Path(folder), css),
                args.outdir / f"camera-video-{name}.png",
            )
            for name, css in (("page", ""), ("opaque", OPAQUE))
        }
        browser.close()
    print(f"blank pixels beside the popup: {counts['page']}, and {counts['opaque']} if opaque")
    if counts["page"] >= BOX_PIXELS:
        print("FAIL  the video leaves a blank box on the map")
        return 1
    if counts["opaque"] < BOX_PIXELS:
        print("This browser doesn't have the fault, so this run proves nothing")
        return 2
    print("PASS  the map is whole beside a playing video")
    return 0


if __name__ == "__main__":
    sys.exit(main())
