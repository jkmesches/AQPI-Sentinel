"""Judge if a radar sees the rain that two other radars show over it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal, TypeAlias

import numpy as np

from .cells import Cells, grow
from .views import View

Verdict: TypeAlias = Literal["silent", "seeing", "unjudged"]

# Fewer agreed cells than this can't be judged. At 100 cells a working radar
# has read as low as 8%, so that limit is only recorded for comparison.
LEAST_CELLS: Final = 200
COMPARE_CELLS: Final = 100
# Under this share of the agreed cells, a radar is silent.
SILENT_SHARE: Final = 0.05
# How far apart the three scans may be.
SPREAD: Final = timedelta(minutes=5)


@dataclass(frozen=True)
class Reading:
    """What one set of frames says about a radar.

    Attributes:
        verdict: Silent, seeing, or unjudged for too little rain in view.
        cells: Cells in the radar's view where both witnesses show rain.
        share: The part of those cells with echo, or None with no cells.
        compare: The verdict with the lower limit, for comparison only.
        first_rain: Cells in view where the C-band shows rain.
        second_rain: Cells in view where KMUX shows rain, or beside it.
    """

    verdict: Verdict
    cells: int
    share: float | None
    compare: Verdict
    first_rain: int
    second_rain: int


def _verdict(cells: int, share: float | None, least: int) -> Verdict:
    """The verdict for a share over a number of cells."""
    if share is None or cells < least:
        return "unjudged"
    return "silent" if share < SILENT_SHARE else "seeing"


def judge(own: Cells, cband: Cells, kmux: Cells, view: View) -> Reading:
    """Judge one radar against the C-band and KMUX.

    KMUX counts one cell further out than it paints, since rain moves between
    scans that are minutes apart.

    Args:
        own: The radar's own frame.
        cband: The C-band's frame, around the same radar.
        kmux: KMUX's frame, around the same radar.
        view: Where this radar normally sees rain.

    Returns:
        The reading.
    """
    first, second = cband.rain & view.usual, grow(kmux.rain) & view.usual
    agreed = first & second
    cells = int(agreed.sum())
    share = float(own.echo[agreed].mean()) if cells else None
    return Reading(
        verdict=_verdict(cells, share, LEAST_CELLS),
        cells=cells,
        share=share,
        compare=_verdict(cells, share, COMPARE_CELLS),
        first_rain=int(first.sum()),
        second_rain=int(second.sum()),
    )


def own_echo(own: Cells, view: View) -> int:
    """How many cells outside its clutter a radar shows echo in."""
    return int(np.count_nonzero(own.echo & ~view.clutter))


def pick(
    own: Sequence[datetime], cband: Sequence[datetime], kmux: Sequence[datetime]
) -> tuple[datetime, datetime, datetime] | None:
    """Pick the newest scans of the three radars that lie within SPREAD.

    KMUX's frames arrive later than the X-bands', so the newest frame of each
    is often not a set.

    Args:
        own: The radar's scan times.
        cband: The C-band's scan times.
        kmux: KMUX's scan times.

    Returns:
        One time from each, for the radar's newest scan that has a set, or
        None. Among its sets, the one with the least spread wins.
    """
    for scan in sorted(own, reverse=True):
        sets = [
            (max(scan, a, b) - min(scan, a, b), (scan, a, b))
            for a in cband
            for b in kmux
            if max(scan, a, b) - min(scan, a, b) <= SPREAD
        ]
        if sets:
            return min(sets)[1]
    return None
