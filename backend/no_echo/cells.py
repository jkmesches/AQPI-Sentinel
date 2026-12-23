"""Reduce a reflectivity frame to where it shows echo and where it shows rain."""

from __future__ import annotations

import io
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, TypeAlias

import numpy as np
import numpy.typing as npt
from PIL import Image

from .geometry import CELLS, SIDE, PixelMap, Site, pixel_map

Mask: TypeAlias = npt.NDArray[np.bool_]

# A pixel at or under this alpha is unpainted, as in checks/imaging.py.
_CLEAR_ALPHA: Final = 10
# The least part of a cell that must be painted to count as echo. A radar that
# had gone deaf still painted single specks in 10 to 12% of its cells.
ECHO_PERCENT: Final = 10
# Mean reflectivity of a cell's painted pixels that counts as rain.
RAIN_DBZ: Final = 20.0
# A frame is 1800 pixels a side at most today. The cap keeps a damaged header
# from asking for gigabytes.
_MOST_PIXELS: Final = 4000 * 4000
# How far, summed over red, green and blue, a pixel may sit from the nearest
# color of the scale before it is not one of the scale's own.
_OFF_SCALE: Final = 30

# The colors the X-band, C-band and NEXRAD plotters share, 5 dBZ apart. The
# first is open below -25 dBZ and the last above 75 dBZ. The dashboard's copy
# is frontend/src/lib/map/ramps/data/aqpi-xband-reflectivity.json.
_LOWEST_DBZ: Final = -27.5
_STEP_DBZ: Final = 5.0
_SCALE: Final = (
    "ccefff cabfcc 987f98 643266 cccbb3 988f66 636363 04e8e6 018ffc 0300fc 02fc02 "
    "01c501 008d00 fcf902 e5bb00 fd9400 fd0000 d30000 bb0000 f700fc 9853c5 fcfcfc"
)
_COLORS: Final = np.array([list(bytes.fromhex(c)) for c in _SCALE.split()], np.int32)
_POWERS: Final = 10 ** ((_LOWEST_DBZ + _STEP_DBZ * np.arange(len(_COLORS))) / 10)
# Half a dB under the limit, since the limit was tested on rounded values.
_RAIN_POWER: Final = 10 ** ((RAIN_DBZ - 0.5) / 10)


class FrameError(ValueError):
    """A picture that can't be read as a reflectivity frame."""


@dataclass(frozen=True)
class Cells:
    """One frame over the 1 km cells around one radar, as flat bitmaps.

    Attributes:
        echo: Cells with at least ECHO_PERCENT of their area painted.
        rain: Cells whose painted pixels average RAIN_DBZ or more.
    """

    echo: Mask
    rain: Mask

    def __post_init__(self) -> None:
        """Refuse bitmaps of another size.

        Raises:
            ValueError: If either bitmap does not hold one bit per cell.
        """
        if self.echo.shape != (CELLS,) or self.rain.shape != (CELLS,):
            raise ValueError(f"expected {CELLS} cells, got {self.echo.shape}, {self.rain.shape}")


def _decode(content: bytes) -> npt.NDArray[np.uint8]:
    """Decode a picture to red, green, blue and alpha.

    Raises:
        FrameError: If it is damaged or too large.
    """
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.width * image.height > _MOST_PIXELS:
                raise FrameError(f"frame of {image.width} x {image.height} pixels is too large")
            return np.asarray(image.convert("RGBA"))
    except (OSError, SyntaxError, Image.DecompressionBombError) as err:
        raise FrameError(f"frame can't be decoded: {err}") from err


def _powers(colors: npt.NDArray[np.uint8]) -> npt.NDArray[np.float64]:
    """Linear reflectivity of each painted pixel, from the nearest scale color.

    Raises:
        FrameError: If most of the colors are not the scale's.
    """
    wide = colors.astype(np.uint32)
    packed = (wide[:, 0] << 16) | (wide[:, 1] << 8) | wide[:, 2]
    unique, which, count = np.unique(packed, return_inverse=True, return_counts=True)
    rgb = np.stack([unique >> 16, (unique >> 8) & 255, unique & 255], axis=1).astype(np.int32)
    away = np.abs(rgb[:, None, :] - _COLORS[None, :, :]).sum(axis=2)
    if count[away.min(axis=1) > _OFF_SCALE].sum() * 2 > len(colors):
        raise FrameError("the frame's colors are not the reflectivity scale's")
    return np.asarray(_POWERS[away.argmin(axis=1)][which])


def _reduce(rgba: npt.NDArray[np.uint8], place: PixelMap) -> Cells:
    """Reduce the block of a frame that covers one radar's cells."""
    block = rgba[place.rows, place.cols]
    painted = (block[:, :, 3] > _CLEAR_ALPHA) & (place.cell >= 0)
    if not painted.any():
        return Cells(np.zeros(CELLS, bool), np.zeros(CELLS, bool))
    cell = place.cell[painted]
    count = np.bincount(cell, minlength=CELLS)
    total = np.bincount(cell, weights=_powers(block[painted][:, :3]), minlength=CELLS)
    echo = (count > 0) & (count * 100 >= ECHO_PERCENT * place.pixels)
    return Cells(echo, (count > 0) & (total >= _RAIN_POWER * count))


def reduce_frame(content: bytes, source: Site, targets: Mapping[str, Site]) -> dict[str, Cells]:
    """Reduce one PNG frame to cells around each radar it is wanted for.

    Args:
        content: The picture, north up and centered on its radar.
        source: The radar that made it.
        targets: The radars to place it around, by id.

    Returns:
        The cells for each id in `targets`.

    Raises:
        FrameError: If the picture is damaged, too large, or not painted in
            the reflectivity colors.
        ValueError: If the frame does not reach one of the targets.
    """
    rgba = _decode(content)
    high, wide = rgba.shape[:2]
    return {
        name: _reduce(rgba, pixel_map(source, target, high, wide))
        for name, target in targets.items()
    }


def grow(mask: Mask) -> Mask:
    """Add the eight neighbors of each marked cell.

    Args:
        mask: One bit per cell.

    Returns:
        A new bitmap, which does not wrap around the square's edges.
    """
    padded = np.pad(mask.reshape(SIDE, SIDE), 1)
    out = np.zeros((SIDE, SIDE), bool)
    for up in range(3):
        for right in range(3):
            out |= padded[up : up + SIDE, right : right + SIDE]
    return np.asarray(out.ravel())
