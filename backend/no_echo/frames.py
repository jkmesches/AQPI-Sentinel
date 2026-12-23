"""The last frames of each radar, reduced to cells and kept in memory."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final

from .cells import Cells, reduce_frame
from .geometry import Site

# Long enough for KMUX's late frames to find an X-band frame of their time.
KEEP: Final = timedelta(minutes=40)


class FrameStore:
    """Reduced frames by radar and scan time.

    A frame is reduced once, in a worker thread, and only the bitmaps are
    kept, about 13 kB a scan. Offers and reads happen on the event loop.
    """

    def __init__(self, sites: Mapping[str, Site], judged: frozenset[str]) -> None:
        """Start empty.

        Args:
            sites: Positions of the radars whose frames are taken.
            judged: The radars to place frames around. A radar in this set
                only gives cells around itself, and any other is a witness
                that gives cells around all of them.
        """
        self._sites = dict(sites)
        self._targets = {name: self._sites[name] for name in sorted(judged)}
        self._kept: dict[str, dict[datetime, dict[str, Cells]]] = {name: {} for name in sites}

    def wants(self, radar: str, scan: datetime) -> bool:
        """Tell whether a frame of this radar and scan is new here."""
        return radar in self._kept and scan not in self._kept[radar]

    async def offer(self, radar: str, scan: datetime, content: bytes) -> None:
        """Reduce and keep a frame, unless it is unknown or already kept.

        Args:
            radar: The radar that made the frame.
            scan: Its scan time, with a zone.
            content: The PNG.

        Raises:
            ValueError: If the frame can't be reduced (FrameError).
        """
        if not self.wants(radar, scan):
            return
        own = {radar: self._targets[radar]} if radar in self._targets else self._targets
        cells = await asyncio.to_thread(reduce_frame, content, self._sites[radar], own)
        kept = self._kept[radar]
        kept[scan] = cells
        newest = max(kept)
        self._kept[radar] = {when: c for when, c in kept.items() if newest - when <= KEEP}

    def scans(self, radar: str, since: datetime, until: datetime) -> list[datetime]:
        """A radar's kept scan times from `since` to `until`, oldest first."""
        return sorted(when for when in self._kept.get(radar, {}) if since <= when <= until)

    def cells(self, radar: str, scan: datetime, around: str) -> Cells:
        """The cells of a kept frame around one radar.

        Raises:
            KeyError: If that frame is not kept.
        """
        return self._kept[radar][scan][around]
