"""Each radar's normal view and clutter, and the file that holds them."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np

from .cells import Mask
from .geometry import CELLS, Site

VERSION: Final = 1
VIEWS_FILE: Final = Path(__file__).with_name("views.json")


class ViewsError(ValueError):
    """A view file that can't be used."""


@dataclass(frozen=True)
class View:
    """What is normal for one radar, over its 1 km cells.

    Attributes:
        usual: Cells where the radar usually has echo when the C-band shows
            rain, without either radar's clutter.
        clutter: Cells the radar often paints in dry weather.
        typical: The median share of the usual cells it sees in rain, 0 to 1.
    """

    usual: Mask
    clutter: Mask
    typical: float


@dataclass(frozen=True)
class Views:
    """The learned views and the radar positions they were learned with.

    Attributes:
        sites: Position and frame reach by radar id, witnesses included.
        radars: The view of each radar that can be judged.
        about: How the views were made, for a person to read.
    """

    sites: Mapping[str, Site]
    radars: Mapping[str, View]
    about: Mapping[str, object]


def _pack(mask: Mask) -> str:
    return base64.b64encode(np.packbits(mask).tobytes()).decode("ascii")


def _unpack(text: object) -> Mask:
    """Unpack one bitmap.

    Raises:
        ViewsError: If it is not one bit per cell.
    """
    if not isinstance(text, str):
        raise ViewsError("a bitmap is not text")
    try:
        raw = base64.b64decode(text, validate=True)
    except binascii.Error as err:
        raise ViewsError(f"a bitmap is not base64: {err}") from err
    if len(raw) * 8 != CELLS:
        raise ViewsError(f"a bitmap holds {len(raw) * 8} cells, not {CELLS}")
    return np.unpackbits(np.frombuffer(raw, np.uint8)).astype(bool)


def dump_views(views: Views) -> str:
    """Write views as text.

    Args:
        views: The views.

    Returns:
        The JSON that `parse_views` reads, ending in a newline.
    """
    return (
        json.dumps(
            {
                "version": VERSION,
                "about": dict(views.about),
                "sites": {k: [s.lat, s.lon, s.half_m] for k, s in sorted(views.sites.items())},
                "radars": {
                    k: {
                        "typical": round(v.typical, 3),
                        "usual": _pack(v.usual),
                        "clutter": _pack(v.clutter),
                    }
                    for k, v in sorted(views.radars.items())
                },
            },
            indent=1,
        )
        + "\n"
    )


def _view(entry: Mapping[str, object]) -> View:
    """Read one radar's entry.

    Raises:
        ViewsError: If its typical share is not between 0 and 1.
    """
    typical = entry["typical"]
    if not isinstance(typical, int | float) or not 0 < typical <= 1:
        raise ViewsError(f"typical share is {typical!r}, not between 0 and 1")
    return View(_unpack(entry["usual"]), _unpack(entry["clutter"]), float(typical))


def parse_views(text: str) -> Views:
    """Read views from JSON text.

    Args:
        text: What `dump_views` wrote.

    Returns:
        The views.

    Raises:
        ViewsError: If it is not JSON, is another version, or has a missing
            or malformed part.
    """
    try:
        doc = json.loads(text)
        version = doc["version"]
        views = Views(
            sites={k: Site(*map(float, v)) for k, v in doc["sites"].items()},
            radars={k: _view(v) for k, v in doc["radars"].items()},
            about=dict(doc["about"]),
        )
    except ViewsError:
        raise
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as err:
        raise ViewsError(f"view file is malformed: {type(err).__name__}: {err}") from err
    if version != VERSION:
        raise ViewsError(f"view file version {version!r}, expected {VERSION}")
    if missing := set(views.radars) - set(views.sites):
        raise ViewsError(f"no position for {sorted(missing)}")
    return views


def load_views(path: Path = VIEWS_FILE) -> Views:
    """Read the view file.

    Args:
        path: The file, which defaults to the one this package ships.

    Returns:
        The views.

    Raises:
        ViewsError: If it is missing, unreadable or malformed.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ViewsError(f"view file can't be read: {err}") from err
    return parse_views(text)
