"""Shared helpers for the no-echo tests: made-up frames, and the replay cases.

`fixtures/no_echo/cases.npz` holds nine stretches of real history, already reduced to 1 km cells.
KMUX's cells there come from a public archive of single-site images. A case has one row per 10
minutes: `echo` is the radar's own, `cband` and `kmux` are where each witness showed rain around
it, and `whole` tells if both witnesses had a picture.
"""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

from backend.no_echo.cells import Cells, Mask  # noqa: E402  # path set up above
from backend.no_echo.geometry import CELLS, SIDE  # noqa: E402  # path set up above
from backend.no_echo.views import View  # noqa: E402  # path set up above

CASES = ROOT / "validation_tests" / "fixtures" / "no_echo" / "cases.npz"
# The published X-band and C-band frame sizes, width first.
XBAND_SIZE = (697, 693)
CBAND_SIZE = (1800, 1800)
GREEN_22 = (0x02, 0xFC, 0x02)
BLUE_17 = (0x03, 0x00, 0xFC)
CYAN_7 = (0x04, 0xE8, 0xE6)


def utc(text: str) -> datetime:
    """Read a UTC time."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def png(pixels: npt.NDArray[np.uint8]) -> bytes:
    """Encode red, green, blue and alpha as a PNG."""
    out = io.BytesIO()
    Image.fromarray(pixels, "RGBA").save(out, "PNG")
    return out.getvalue()


def frame(
    size: tuple[int, int] = XBAND_SIZE,
    color: tuple[int, int, int] = GREEN_22,
    box: tuple[slice, slice] = (slice(None), slice(None)),
) -> bytes:
    """Draw a frame with one block painted, given as rows and columns."""
    pixels = np.zeros((size[1], size[0], 4), np.uint8)
    pixels[box] = (*color, 255)
    return png(pixels)


def blank(size: tuple[int, int] = XBAND_SIZE) -> bytes:
    """Draw a frame with nothing painted."""
    return png(np.zeros((size[1], size[0], 4), np.uint8))


def none() -> Mask:
    """A bitmap with no cell marked."""
    return np.zeros(CELLS, bool)


def every() -> Mask:
    """A bitmap with all cells marked."""
    return np.ones(CELLS, bool)


def first(count: int) -> Mask:
    """A bitmap with `count` cells marked, in whole rows from the south."""
    return np.arange(CELLS) < count


def rows(count: int) -> Mask:
    """A bitmap with `count` rows of cells marked."""
    return first(count * SIDE)


def cells(echo: Mask | None = None, rain: Mask | None = None) -> Cells:
    """Cells with the given bitmaps, empty where not given."""
    return Cells(none() if echo is None else echo, none() if rain is None else rain)


def open_view(typical: float = 0.97) -> View:
    """A view with no blocked ground and no clutter."""
    return View(every(), none(), typical)


@dataclass(frozen=True)
class Moment:
    """One row of a replay case, with None for a missing pair of witnesses."""

    scan: datetime
    own: Cells
    cband: Cells | None
    kmux: Cells | None


def case(name: str) -> tuple[str, Iterator[Moment]]:
    """Read a replay case as its radar and its moments."""
    with np.load(CASES) as store:
        data = {k.split("/")[1]: store[k] for k in store.files if k.startswith(f"{name}/")}

    def moments() -> Iterator[Moment]:
        masks = {
            key: np.unpackbits(data[key], axis=1).astype(bool) for key in ("echo", "cband", "kmux")
        }
        for i, minute in enumerate(data["minutes"]):
            whole = bool(data["whole"][i])
            yield Moment(
                datetime.fromtimestamp(int(minute) * 60, UTC),
                cells(echo=masks["echo"][i]),
                cells(rain=masks["cband"][i]) if whole else None,
                cells(rain=masks["kmux"][i]) if whole else None,
            )

    return str(data["radar"]), moments()
