#!/usr/bin/env python3
"""Learn each X-band radar's normal view and clutter from a folder of frames.

The checks in backend/checks/layer3_echo.py judge a radar only on ground it
normally sees, which backend/no_echo/views.json holds. Run this again when a
radar moves or its scan angles change, on at least one rainy month of frames:

    python scripts/learn_echo_views.py FRAMES \
        --outages backend/no_echo/outages.json --out backend/no_echo/views.json

FRAMES is searched for reflectivity frames under their published names, in any
folders. The first frame of each radar in each 10 minutes is used. The outage
file lists the stretches to leave out, and a person must have checked it, since
an outage left in teaches the map that the radar can't see that ground. So does
a day when the C-band alone paints rain, so leave the frames of those days out
of FRAMES. docs/09-radar-no-echo.md lists the known ones.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.no_echo.cells import Cells, FrameError, Mask, reduce_frame  # noqa: E402  path set above
from backend.no_echo.geometry import CELLS, Site  # noqa: E402  path set above
from backend.no_echo.learn import Outage, learn_view, often  # noqa: E402  path set above
from backend.no_echo.views import View, Views, dump_views, load_views  # noqa: E402  path set above

WITNESS: Final = "CBAND"
FOLDERS: Final = {
    "scvw": "XSCV",
    "scwa": "XSCW",
    "scrz": "XSCR",
    "swyr": "XSWR",
    "ebay": "XEBY",
    "sscb": WITNESS,
}
NAME: Final = re.compile(rf"({'|'.join(FOLDERS)})_CorrReflectivity_(\d{{8}}-\d{{4}})\.png")
BIN_MINUTES: Final = 10
# It is dry when no X-band has echo in more than this share of its cells.
DRY_SHARE: Final = 0.01


@dataclass(frozen=True)
class Picture:
    """One frame file.

    Attributes:
        radar: The radar's id.
        scan: Its scan time.
        path: Where the file is.
    """

    radar: str
    scan: datetime
    path: Path

    @property
    def slot(self) -> datetime:
        """The start of the 10 minutes the scan falls in."""
        return self.scan.replace(minute=self.scan.minute // BIN_MINUTES * BIN_MINUTES)


def find_pictures(root: Path) -> list[Picture]:
    """The first frame of each radar in each 10 minutes under a folder."""
    first: dict[tuple[str, datetime], Picture] = {}
    for path in root.rglob("*.png"):
        if match := NAME.fullmatch(path.name):
            scan = datetime.strptime(match[2], "%Y%m%d-%H%M").replace(tzinfo=UTC)
            picture = Picture(FOLDERS[match[1]], scan, path)
            key = picture.radar, picture.slot
            if key not in first or scan < first[key].scan:
                first[key] = picture
    return sorted(first.values(), key=lambda p: (p.slot, p.radar))


def read_outages(path: Path) -> list[Outage]:
    """Read the reviewed outage list.

    Args:
        path: A JSON file with an `outages` list of radar, start and end.

    Returns:
        The outages.

    Raises:
        ValueError: If an entry is malformed.
    """
    try:
        return [
            Outage(o["radar"], datetime.fromisoformat(o["start"]), datetime.fromisoformat(o["end"]))
            for o in json.loads(path.read_text(encoding="utf-8"))["outages"]
        ]
    except (KeyError, TypeError) as err:
        raise ValueError(f"{path} is not an outage list: {err!r}") from err


def reduce_picture(job: tuple[Path, Site, dict[str, Site]]) -> dict[str, bytes] | None:
    """Reduce one file to packed bitmaps, or None when it is damaged."""
    path, source, targets = job
    try:
        cells = reduce_frame(path.read_bytes(), source, targets)
    except (OSError, FrameError) as err:
        print(f"left out {path.name}: {err}", file=sys.stderr)
        return None
    return {k: np.packbits(np.concatenate([c.echo, c.rain])).tobytes() for k, c in cells.items()}


def unpack(raw: bytes) -> Cells:
    """Undo the packing of `reduce_picture`."""
    bits = np.unpackbits(np.frombuffer(raw, np.uint8)).astype(bool)
    return Cells(bits[:CELLS], bits[CELLS:])


def stack(rows: Iterable[Mask]) -> Mask:
    """Stack bitmaps, one per row, also when there are none."""
    listed = list(rows)
    return np.stack(listed) if listed else np.zeros((0, CELLS), bool)


@dataclass
class History:
    """The reduced frames of one folder.

    Attributes:
        own: Each X-band's frames around itself, by radar and slot.
        witness: The C-band's frames around each X-band, by radar and slot.
    """

    own: dict[str, dict[datetime, Cells]]
    witness: dict[str, dict[datetime, Cells]]

    def dry_slots(self) -> set[datetime]:
        """The slots where every X-band that reported was nearly empty."""
        most: dict[datetime, float] = {}
        for frames in self.own.values():
            for slot, cells in frames.items():
                most[slot] = max(most.get(slot, 0.0), float(cells.echo.mean()))
        return {slot for slot, share in most.items() if share < DRY_SHARE}

    def learn(self, radar: str, outages: list[Outage]) -> View:
        """Learn one radar's view, without its outages.

        Raises:
            ViewsError: If there are too few dry or rainy frames.
        """
        own = {
            slot: cells
            for slot, cells in self.own[radar].items()
            if not any(o.covers(radar, slot) for o in outages)
        }
        witness, dry = self.witness[radar], self.dry_slots()
        both = sorted(own.keys() & witness.keys())
        return learn_view(
            echo=stack(own[s].echo for s in both),
            rain=stack(witness[s].rain for s in both),
            clutter=often(stack(c.echo for s, c in own.items() if s in dry)),
            false_rain=often(stack(c.rain for s, c in witness.items() if s in dry)),
        )


def read_history(pictures: list[Picture], sites: dict[str, Site], workers: int) -> History:
    """Reduce the frames, several at a time."""
    judged = {radar: sites[radar] for radar in FOLDERS.values() if radar != WITNESS}
    jobs = [
        (p.path, sites[p.radar], judged if p.radar == WITNESS else {p.radar: judged[p.radar]})
        for p in pictures
    ]
    history = History({radar: {} for radar in judged}, {radar: {} for radar in judged})
    with ProcessPoolExecutor(workers) as pool:
        for picture, packed in zip(
            pictures, pool.map(reduce_picture, jobs, chunksize=32), strict=True
        ):
            side = history.witness if picture.radar == WITNESS else history.own
            for around, raw in (packed or {}).items():
                side[around][picture.slot] = unpack(raw)
    return history


def main() -> int:
    """Learn the views and write the file."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("frames", type=Path)
    parser.add_argument("--outages", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sites", type=Path, help="a view file to take positions from")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    sites = dict((load_views(args.sites) if args.sites else load_views()).sites)
    outages = read_outages(args.outages)
    pictures = find_pictures(args.frames)
    if not pictures:
        parser.error(f"no reflectivity frames under {args.frames}")
    history = read_history(pictures, sites, args.workers)
    radars = {radar: history.learn(radar, outages) for radar in history.own}
    about = {
        "made_by": "scripts/learn_echo_views.py",
        "frames": len(pictures),
        "from": pictures[0].scan.isoformat(),
        "to": pictures[-1].scan.isoformat(),
        "left_out": [
            f"{o.radar} {o.start:%Y-%m-%d %H:%M} to {o.end:%Y-%m-%d %H:%M}" for o in outages
        ],
    }
    args.out.write_text(dump_views(Views(sites, radars, about)), encoding="utf-8")
    for radar, view in radars.items():
        print(
            f"{radar}: {view.usual.sum()} usual cells, {view.clutter.sum()} clutter, "
            f"typical share {view.typical:.3f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
