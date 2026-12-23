"""Where a radar frame's pixels fall on the 1 km cells around a radar."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Final, TypeAlias

import numpy as np
import numpy.typing as npt

Floats: TypeAlias = npt.NDArray[np.float64]

# The square of 1 km cells around an X-band radar, which reaches 40 km.
SIDE: Final = 80
CELLS: Final = SIDE * SIDE
CELL_M: Final = 1000.0

# WGS84.
_AXIS_M: Final = 6378137.0
_ECC2: Final = 0.00669437999014
# The mid-latitude formula settles to under a millimeter in this many rounds
# at the 400 km a frame can span.
_ROUNDS: Final = 6


@dataclass(frozen=True)
class Site:
    """A radar's position and the reach of its square frame.

    Attributes:
        lat: Degrees north.
        lon: Degrees east.
        half_m: Half the side of the frame, in meters.
    """

    lat: float
    lon: float
    half_m: float

    def __post_init__(self) -> None:
        """Refuse a position or reach no radar can have.

        Raises:
            ValueError: If a value is out of range or not finite.
        """
        if not (-80 < self.lat < 80 and -180 <= self.lon <= 180):
            raise ValueError(f"not a radar position: {self.lat}, {self.lon}")
        if not 1_000 <= self.half_m <= 500_000:
            raise ValueError(f"not a frame reach in meters: {self.half_m}")


@dataclass(frozen=True)
class PixelMap:
    """The part of a frame that covers a radar's cells.

    Attributes:
        rows: The frame rows it spans.
        cols: The frame columns it spans.
        cell: The cell of each pixel in that block, or -1 outside the square.
        pixels: How many pixels fall in each cell.
    """

    rows: slice
    cols: slice
    cell: npt.NDArray[np.int16]
    pixels: npt.NDArray[np.int32]


def _radii(lat: Floats) -> tuple[Floats, Floats]:
    """The meridian and prime vertical radii of curvature, in meters."""
    w = 1 - _ECC2 * np.sin(lat) ** 2
    return _AXIS_M * (1 - _ECC2) / w**1.5, _AXIS_M / np.sqrt(w)


def to_degrees(site: Site, east: Floats, north: Floats) -> tuple[Floats, Floats]:
    """Latitude and longitude of points given in meters from a site.

    Uses the mid-latitude formula. Over the corners of a 400 km frame it was
    within 65 m of the azimuthal equidistant projection the plotters use.

    Args:
        site: Where the meters are counted from.
        east: Meters east along the ground.
        north: Meters north along the ground.

    Returns:
        Latitude and longitude in degrees.
    """
    lat0 = np.radians(site.lat)
    far, bearing = np.hypot(east, north), np.arctan2(east, north)
    dlat, dlon = np.zeros_like(far), np.zeros_like(far)
    for _ in range(_ROUNDS):
        mid = lat0 + dlat / 2
        meridian, vertical = _radii(mid)
        middle = bearing + dlon * np.sin(mid) / 2
        dlat = far * np.cos(middle) / meridian
        dlon = far * np.sin(middle) / (vertical * np.cos(mid))
    return np.degrees(lat0 + dlat), site.lon + np.degrees(dlon)


def to_meters(site: Site, lat: Floats, lon: Floats) -> tuple[Floats, Floats]:
    """Meters east and north of a site, the inverse of `to_degrees`.

    Args:
        site: Where the meters are counted from.
        lat: Degrees north.
        lon: Degrees east.

    Returns:
        Meters east and meters north along the ground.
    """
    lat0 = np.radians(site.lat)
    dlat, dlon = np.radians(lat) - lat0, np.radians(lon - site.lon)
    mid = lat0 + dlat / 2
    meridian, vertical = _radii(mid)
    up, right = dlat * meridian, dlon * vertical * np.cos(mid)
    far = np.hypot(up, right)
    bearing = np.arctan2(right, up) - dlon * np.sin(mid) / 2
    return far * np.sin(bearing), far * np.cos(bearing)


def cells_of(east: Floats, north: Floats) -> npt.NDArray[np.int16]:
    """The cell of each point around the radar in the middle.

    Args:
        east: Meters east of the radar.
        north: Meters north of the radar.

    Returns:
        Cell numbers that run east along a row, with the rows running north,
        and -1 for a point outside the square.
    """
    col = np.floor(east / CELL_M + SIDE / 2)
    row = np.floor(north / CELL_M + SIDE / 2)
    inside = (col >= 0) & (col < SIDE) & (row >= 0) & (row < SIDE)
    return np.where(inside, row * SIDE + col, -1).astype(np.int16)


def _bounds(source: Site, target: Site) -> tuple[float, float, float, float]:
    """West, east, south and north limits of a target's square, in source meters."""
    half = SIDE * CELL_M / 2
    edge, side = np.linspace(-half, half, SIDE + 1), np.full(SIDE + 1, half)
    x, y = np.concatenate([edge, edge, -side, side]), np.concatenate([-side, side, edge, edge])
    if source != target:
        x, y = to_meters(source, *to_degrees(target, x, y))
    # A cell of margin, since the square's sides are not quite straight here.
    return (
        float(x.min()) - CELL_M,
        float(x.max()) + CELL_M,
        float(y.min()) - CELL_M,
        float(y.max()) + CELL_M,
    )


@lru_cache(maxsize=32)
def pixel_map(source: Site, target: Site, high: int, wide: int) -> PixelMap:
    """Map a north-up frame of `source` to the cells around `target`.

    Args:
        source: The radar the frame is centered on.
        target: The radar the cells are centered on.
        high: The frame's height in pixels.
        wide: The frame's width in pixels, which can differ from the height.

    Returns:
        The block of the frame that covers the cells.

    Raises:
        ValueError: If the frame does not reach the cells at all.
    """
    west, east, south, north = _bounds(source, target)
    across = ((np.arange(wide) + 0.5) * 2 / wide - 1) * source.half_m
    down = (1 - (np.arange(high) + 0.5) * 2 / high) * source.half_m
    # Only the block is placed. Placing all 3.2 million pixels of a C-band
    # frame around five radars took 5 s and 385 MB, against 0.4 s and 52 MB.
    cols = np.flatnonzero((across >= west) & (across <= east))
    rows = np.flatnonzero((down >= south) & (down <= north))
    if not rows.size or not cols.size:
        raise ValueError("the frame does not reach the radar's cells")
    x, y = np.meshgrid(across[cols], down[rows])
    if source != target:
        x, y = to_meters(target, *to_degrees(source, x, y))
    cell = cells_of(x, y)
    pixels = np.bincount(cell[cell >= 0], minlength=CELLS).astype(np.int32)
    return PixelMap(
        slice(int(rows[0]), int(rows[-1]) + 1),
        slice(int(cols[0]), int(cols[-1]) + 1),
        cell,
        pixels,
    )


def disc(reach_km: float) -> npt.NDArray[np.bool_]:
    """The cells whose centers lie within `reach_km` of the radar."""
    axis = np.arange(SIDE) - SIDE / 2 + 0.5
    return np.asarray(np.hypot(*np.meshgrid(axis, axis)).ravel() < reach_km)
