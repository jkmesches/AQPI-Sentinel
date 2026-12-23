"""Learn a radar's normal view and clutter from its past frames."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

import numpy as np

from .cells import Mask
from .geometry import disc
from .rule import LEAST_CELLS
from .views import View, ViewsError

# A cell painted in more than this share of the dry frames is clutter.
CLUTTER_SHARE: Final = 0.05
# A cell is in the usual view when the radar has echo there in at least this
# share of the frames where the C-band shows rain, over enough of them.
USUAL_SHARE: Final = 0.5
LEAST_WET: Final = 10
LEAST_DRY: Final = 50
# The frames end at 40 km, so the last cells are only partly covered.
REACH_KM: Final = 39.0


@dataclass(frozen=True)
class Outage:
    """A stretch to leave out, checked by a person.

    Attributes:
        radar: The radar's id.
        start: First moment to leave out.
        end: Last moment to leave out.
    """

    radar: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Refuse a stretch without zones or that ends before it starts.

        Raises:
            ValueError: If either holds.
        """
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError(f"outage times need a zone: {self}")
        if self.end <= self.start:
            raise ValueError(f"outage ends before it starts: {self}")

    def covers(self, radar: str, when: datetime) -> bool:
        """Tell whether a radar's scan falls in the stretch."""
        return radar == self.radar and self.start <= when <= self.end


def often(frames: Mask) -> Mask:
    """The cells marked in more than CLUTTER_SHARE of dry frames, one per row.

    Raises:
        ViewsError: If there are too few frames to tell.
    """
    if len(frames) < LEAST_DRY:
        raise ViewsError(f"{len(frames)} dry frames, and it takes {LEAST_DRY}")
    return np.asarray(frames.mean(axis=0) > CLUTTER_SHARE)


def learn_view(echo: Mask, rain: Mask, clutter: Mask, false_rain: Mask) -> View:
    """Learn one radar's view from frames taken at the same times.

    Args:
        echo: The radar's echo, one frame per row, with its outages left out.
        rain: The C-band's rain around the radar, for the same rows.
        clutter: Cells the radar often paints in dry weather.
        false_rain: Cells the C-band often calls rain in dry weather.

    Returns:
        The view.

    Raises:
        ViewsError: If the rows differ, or the radar never saw enough rain.
    """
    if echo.shape != rain.shape:
        raise ViewsError(f"frames don't match: {echo.shape} and {rain.shape}")
    wet = rain.sum(axis=0)
    seen = (rain & echo).sum(axis=0)
    usual = (wet >= LEAST_WET) & (seen >= USUAL_SHARE * wet)
    usual &= disc(REACH_KM) & ~clutter & ~false_rain
    cells = (rain & usual).sum(axis=1)
    enough = cells >= LEAST_CELLS
    if not enough.any():
        raise ViewsError("no frame shows enough rain in the radar's usual view")
    shares = (rain & usual & echo).sum(axis=1)[enough] / cells[enough]
    return View(usual, clutter, float(np.median(shares)))
