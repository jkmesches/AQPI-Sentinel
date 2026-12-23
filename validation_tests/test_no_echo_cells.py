"""From a picture to 1 km cells: placement, the 10% step, rain, and pictures that can't be read.

Run with pytest from the project root:

    python -m pytest validation_tests/test_no_echo_cells.py
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import numpy as np
import pytest
from no_echo_support import (
    BLUE_17,
    CBAND_SIZE,
    CYAN_7,
    GREEN_22,
    XBAND_SIZE,
    blank,
    cells,
    frame,
    none,
    png,
    utc,
)
from PIL import Image

from backend.no_echo import cells as cells_module
from backend.no_echo.cells import FrameError, grow, reduce_frame
from backend.no_echo.frames import KEEP, FrameStore
from backend.no_echo.geometry import (
    CELLS,
    SIDE,
    Site,
    cells_of,
    disc,
    pixel_map,
    to_degrees,
    to_meters,
)
from backend.no_echo.views import load_views

SITES = dict(load_views().sites)
XSWR, CBAND = SITES["XSWR"], SITES["CBAND"]
NOON = utc("2026-12-21 12:00")


def own(content: bytes) -> cells_module.Cells:
    """Reduce an XSWR frame around itself."""
    return reduce_frame(content, XSWR, {"XSWR": XSWR})["XSWR"]


# --- geometry -------------------------------------------------------------


def test_degrees_match_the_ellipsoid() -> None:
    """Reference points from PROJ's azimuthal equidistant projection on WGS84."""
    east, north = np.array([0.0, 100_000.0, -120_000.0]), np.array([100_000.0, 0.0, -90_000.0])
    lat, lon = to_degrees(CBAND, east, north)
    assert lat == pytest.approx([38.927806, 38.021434, 37.208251], abs=2e-4)
    assert lon == pytest.approx([-122.71632, -121.577429, -124.068154], abs=2e-4)


def test_meters_undo_degrees() -> None:
    rng = np.random.default_rng(3)
    east, north = rng.uniform(-170_000, 170_000, (2, 500))
    back_east, back_north = to_meters(CBAND, *to_degrees(CBAND, east, north))
    assert np.hypot(back_east - east, back_north - north).max() < 1.0


def test_cells_run_east_then_north() -> None:
    east, north = (
        np.array([-39_999.0, 39_999.0, -39_999.0]),
        np.array([-39_999.0, -39_999.0, 39_999.0]),
    )
    assert cells_of(east, north).tolist() == [0, SIDE - 1, SIDE * (SIDE - 1)]


def test_points_outside_the_square_have_no_cell() -> None:
    edge = np.array([40_000.0, 0.0, -40_001.0, 0.0])
    assert cells_of(edge, edge[::-1].copy()).tolist()[0] == -1
    assert (cells_of(np.array([0.0, 0.0]), np.array([40_000.0, -40_001.0])) == -1).all()


@pytest.mark.parametrize("target", ["XSCV", "XSCW", "XSCR", "XSWR", "XEBY"])
def test_the_block_placed_is_the_whole_square(target: str) -> None:
    """The shortcut over a witness frame loses no pixel that placing all of them finds."""
    side = 450
    axis = ((np.arange(side) + 0.5) * 2 / side - 1) * CBAND.half_m
    x, y = np.meshgrid(axis, -axis)
    whole = cells_of(*to_meters(SITES[target], *to_degrees(CBAND, x, y)))
    place = pixel_map(CBAND, SITES[target], side, side)
    rebuilt = np.full((side, side), -1, np.int16)
    rebuilt[place.rows, place.cols] = place.cell
    assert (rebuilt == whole).all()
    assert (place.pixels == np.bincount(whole[whole >= 0], minlength=CELLS)).all()


def test_a_frame_that_reaches_no_cell_is_refused() -> None:
    with pytest.raises(ValueError, match="does not reach"):
        pixel_map(XSWR, SITES["XSCW"], 100, 100)


@pytest.mark.parametrize(
    ("lat", "lon", "half"),
    [(91, 0, 4e4), (float("nan"), 0, 4e4), (37, 181, 4e4), (37, -122, 0), (37, -122, 1e9)],
)
def test_impossible_sites_are_refused(lat: float, lon: float, half: float) -> None:
    with pytest.raises(ValueError, match="not a"):
        Site(lat, lon, half)


def test_disc_leaves_the_corners_out() -> None:
    inside = disc(39).reshape(SIDE, SIDE)
    assert inside[SIDE // 2, SIDE // 2]
    assert not inside[0, 0]
    assert inside.sum() == pytest.approx(np.pi * 39**2, rel=0.01)


# --- cells ----------------------------------------------------------------


def test_a_full_frame_fills_every_cell() -> None:
    got = own(frame())
    assert got.echo.all()
    assert got.rain.all()


def test_a_blank_frame_has_no_echo() -> None:
    got = own(blank())
    assert not got.echo.any()
    assert not got.rain.any()


def test_the_top_left_pixel_is_the_northwest_cell() -> None:
    got = own(frame(box=(slice(0, 20), slice(0, 20))))
    marked = np.flatnonzero(got.echo)
    assert SIDE * (SIDE - 1) in marked
    assert set(marked // SIDE) <= {SIDE - 1, SIDE - 2, SIDE - 3}
    assert set(marked % SIDE) <= {0, 1, 2}


def test_echo_needs_a_tenth_of_the_cell() -> None:
    """Five of about 76 pixels are specks, and eight or more are echo."""
    place = pixel_map(XSWR, XSWR, XBAND_SIZE[1], XBAND_SIZE[0])
    cell = 40 * SIDE + 40
    row, col = np.nonzero(place.cell == cell)
    needed = int(np.ceil(place.pixels[cell] / 10))
    for count, seen in ((needed - 1, False), (needed, True)):
        pixels = np.zeros((XBAND_SIZE[1], XBAND_SIZE[0], 4), np.uint8)
        pixels[row[:count] + place.rows.start, col[:count] + place.cols.start] = (*GREEN_22, 255)
        got = own(png(pixels))
        assert got.echo[cell] == seen
        assert got.rain[cell]


@pytest.mark.parametrize(("color", "rain"), [(GREEN_22, True), (BLUE_17, False), (CYAN_7, False)])
def test_rain_starts_at_20_dbz(color: tuple[int, int, int], rain: bool) -> None:
    got = own(frame(color=color))
    assert got.echo.all()
    assert got.rain.all() == rain
    assert got.rain.any() == rain


@pytest.mark.parametrize(("alpha", "painted"), [(10, False), (11, True)])
def test_faint_pixels_are_not_painted(alpha: int, painted: bool) -> None:
    pixels = np.zeros((693, 697, 4), np.uint8)
    pixels[:] = (*GREEN_22, alpha)
    assert own(png(pixels)).echo.any() == painted


def test_a_mixed_picture_matches_a_plain_recount() -> None:
    """Counts each cell pixel by pixel, the way the rule is written down."""
    rng = np.random.default_rng(11)
    scale = cells_module._COLORS.astype(np.uint8)
    dbz = -27.5 + 5 * np.arange(len(scale))
    high, wide = 160, 171
    band = rng.integers(4, 16, (high, wide))
    pixels = np.zeros((high, wide, 4), np.uint8)
    pixels[:, :, :3] = scale[band]
    pixels[:, :, 3] = np.where(rng.random((high, wide)) < 0.3, 255, 0)
    seen: dict[int, list[float | None]] = {}
    for row in range(high):
        for col in range(wide):
            east = (col + 0.5) * 80 / wide
            north = 80 - (row + 0.5) * 80 / high
            value = float(dbz[band[row, col]]) if pixels[row, col, 3] else None
            seen.setdefault(int(north) * SIDE + int(east), []).append(value)
    got = own(png(pixels))
    assert len(seen) == CELLS
    for cell, values in seen.items():
        painted = [v for v in values if v is not None]
        assert got.echo[cell] == (len(painted) >= 0.1 * len(values) and bool(painted)), cell
        if painted:
            mean = 10 * np.log10(np.mean([10 ** (v / 10) for v in painted]))
            assert got.rain[cell] == (mean >= 19.5), cell


def test_echo_is_exactly_a_tenth_or_more() -> None:
    """An 800-pixel frame gives 100 pixels a cell, which makes a tenth exact."""
    for count, expected in ((9, False), (10, True)):
        pixels = np.zeros((800, 800, 4), np.uint8)
        pixels[0, :count] = (*GREEN_22, 255)
        assert own(png(pixels)).echo[SIDE * (SIDE - 1)] == expected


def test_a_few_odd_colors_are_tolerated() -> None:
    """Up to half the painted pixels may be off the scale, such as a printed label."""
    for odd, fine in ((400, True), (401, False)):
        pixels = np.zeros((800, 800, 4), np.uint8)
        pixels[0] = (*GREEN_22, 255)
        pixels[0, :odd] = (120, 60, 20, 255)
        if fine:
            assert own(png(pixels)).echo.any()
        else:
            with pytest.raises(FrameError, match="colors"):
                _ = own(png(pixels))


def test_the_c_band_lands_on_each_radar() -> None:
    """A block drawn 10 km around XSWR's place on the C-band frame covers its middle only."""
    lat, lon = np.array(XSWR.lat), np.array(XSWR.lon)
    east, north = to_meters(CBAND, lat, lon)
    scale = CBAND_SIZE[0] / (2 * CBAND.half_m)
    col, row = int((east + CBAND.half_m) * scale), int((CBAND.half_m - north) * scale)
    reach = int(5_000 * scale)
    box = (slice(row - reach, row + reach), slice(col - reach, col + reach))
    got = reduce_frame(frame(CBAND_SIZE, box=box), CBAND, {"XSWR": XSWR, "XSCW": SITES["XSCW"]})
    marked = got["XSWR"].rain.reshape(SIDE, SIDE)
    assert marked[36:44, 36:44].all()
    assert marked.sum() == pytest.approx(100, abs=25)
    assert not got["XSCW"].rain.any()


@pytest.mark.parametrize(
    "content", [b"", b"not a picture", b"\x89PNG\r\n\x1a\n" + b"\0" * 64, frame()[:900]]
)
def test_damaged_pictures_are_refused(content: bytes) -> None:
    with pytest.raises(FrameError, match="can't be decoded"):
        _ = own(content)


def test_an_oversize_picture_is_refused_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("decoded")

    content = blank((4001, 4000))
    monkeypatch.setattr(Image.Image, "convert", explode)
    with pytest.raises(FrameError, match="too large"):
        _ = own(content)


def test_a_picture_in_other_colors_is_refused() -> None:
    """A gray map or a changed palette must not be read as some dBZ."""
    with pytest.raises(FrameError, match="colors"):
        _ = own(frame(color=(120, 60, 20)))


def test_grow_adds_neighbors_and_does_not_wrap() -> None:
    mask = none()
    mask[0] = True
    assert np.flatnonzero(grow(mask)).tolist() == [0, 1, SIDE, SIDE + 1]
    mask = none()
    mask[40 * SIDE + 40] = True
    assert grow(mask).sum() == 9


def test_cells_of_another_size_are_refused() -> None:
    with pytest.raises(ValueError, match=str(CELLS)):
        cells(echo=np.zeros(10, bool))


def test_the_colors_match_the_dashboards_ramp() -> None:
    """The two copies of the scale must not drift apart."""
    import json

    from no_echo_support import ROOT

    ramp = json.loads(
        (ROOT / "frontend/src/lib/map/ramps/data/aqpi-xband-reflectivity.json").read_text()
    )
    colors = ["#" + bytes(c.tolist()).hex() for c in cells_module._COLORS.astype(np.uint8)]
    assert colors == [s["color"] for s in ramp["stops"]]
    values = 10 * np.log10(cells_module._POWERS)
    assert values == pytest.approx([s["value"] for s in ramp["stops"]])


# --- the store ------------------------------------------------------------


def store() -> FrameStore:
    return FrameStore(SITES, frozenset({"XSWR", "XSCR"}))


def test_a_radar_gives_cells_around_itself_and_a_witness_around_all() -> None:
    async def run() -> None:
        held = store()
        await held.offer("XSWR", NOON, frame())
        await held.offer("CBAND", NOON, frame(CBAND_SIZE))
        assert held.cells("XSWR", NOON, "XSWR").echo.all()
        assert held.cells("CBAND", NOON, "XSCR").rain.all()
        with pytest.raises(KeyError):
            held.cells("XSWR", NOON, "XSCR")

    asyncio.run(run())


def test_a_frame_is_reduced_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def counted(*args: Any) -> dict[str, cells_module.Cells]:
        calls.append(1)
        return reduce_frame(*args)

    monkeypatch.setattr("backend.no_echo.frames.reduce_frame", counted)

    async def run() -> None:
        held = store()
        for _ in range(3):
            await held.offer("XSWR", NOON, frame())
        await held.offer("KXXX", NOON, frame())

    asyncio.run(run())
    assert len(calls) == 1


def test_old_frames_are_dropped() -> None:
    async def run() -> None:
        held = store()
        for minutes in (0, 10, 41):
            await held.offer("XSWR", NOON + timedelta(minutes=minutes), blank())
        kept = held.scans("XSWR", NOON - KEEP, NOON + 2 * KEEP)
        assert kept == [NOON + timedelta(minutes=10), NOON + timedelta(minutes=41)]
        assert held.scans("XSWR", NOON, NOON + timedelta(minutes=20)) == kept[:1]
        assert held.scans("nobody", NOON, NOON) == []

    asyncio.run(run())


def test_a_bad_frame_is_not_kept() -> None:
    async def run() -> None:
        held = store()
        with pytest.raises(FrameError):
            await held.offer("XSWR", NOON, b"junk")
        assert held.wants("XSWR", NOON)

    asyncio.run(run())
