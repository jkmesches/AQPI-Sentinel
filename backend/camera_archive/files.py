"""The saved pictures on disk. The functions here block, so they run on a pool of their own.

A picture is at `<root>/<day>/<camera>/<time>.jpg`, with both times in UTC, and a day's record is
at `<root>/<day>/day.json`.
"""

from __future__ import annotations

import contextlib
import enum
import io
import logging
import os
import re
import secrets
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

from ..storage_io import require_marker
from .days import DayRecord, read_record

log = logging.getLogger(__name__)

RECORD = "day.json"
_CAMERA_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
# Caltrans's card at any size comes out the same at this one.
_SAMPLE = (64, 48)
# Caltrans's pictures have 83,200. A small file can unpack to gigabytes, so the size is looked
# at before the picture is.
MAX_PIXELS = 2_000_000


class Outcome(enum.Enum):
    """What became of a picture that was to be saved."""

    SAVED = enum.auto()
    THERE = enum.auto()
    CARD = enum.auto()


def is_unavailable_card(content: bytes) -> bool:
    """Tell Caltrans's "Temporarily Unavailable" card from a picture.

    The same test as `isUnavailableCard` in frontend/src/lib/map/cameras.ts, which has the
    numbers it is based on.

    Args:
        content: A JPEG file.

    Returns:
        True for the card.

    Raises:
        OSError: If the file is cut short, isn't a JPEG, or has over `MAX_PIXELS`.
    """
    with Image.open(io.BytesIO(content), formats=["JPEG"]) as image:
        if image.width * image.height > MAX_PIXELS:
            raise OSError(f"the picture is too large, {image.width} x {image.height}")
        small = image.convert("RGB").resize(_SAMPLE, Image.Resampling.NEAREST)
    # The time is on a gray bar along the bottom.
    pixels = np.asarray(small, dtype=np.int16)[: int(_SAMPLE[1] * 0.88)]
    red, green, blue = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    white = pixels.min(axis=2) >= 245
    dark = np.maximum(red, green)
    navy = (dark < 90) & (blue < 200) & (blue - dark > 40)
    return bool(white.mean() >= 0.8 and navy.mean() >= 0.02)


def _write_whole(path: Path, content: bytes) -> None:
    """Write a file so that it is either complete or not there.

    Raises:
        OSError: If the store refuses the write.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        part.write_bytes(content)
        os.replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):  # the write's own error is raised below
            part.unlink(missing_ok=True)
        raise


class PictureFiles:
    """The folder of saved pictures.

    Args:
        store: The image archive's root, which has the marker file.
        marker: The marker's name, or None for no such test. See storage_io.py.
    """

    def __init__(self, store: Path, marker: str | None) -> None:
        self._store = store
        self._marker = marker
        self.root = store / "cameras"

    def save(self, camera: str, taken_at: datetime, content: bytes) -> Outcome:
        """Save one picture, unless it is a card or is there already.

        Args:
            camera: The camera's id.
            taken_at: When the picture was made, with a zone.
            content: The JPEG file.

        Returns:
            Whether it was saved, was there already, or is a card.

        Raises:
            ValueError: If the id could name another folder.
            OSError: If the picture is damaged, or the store refuses the write.
            StorageNotMountedError: If the store isn't attached.
        """
        if not _CAMERA_ID.fullmatch(camera):
            raise ValueError(f"not a camera id: {camera!r}")
        if is_unavailable_card(content):
            return Outcome.CARD
        require_marker(self._store, self._marker)
        taken = taken_at.astimezone(UTC)
        path = self.root / taken.date().isoformat() / camera / f"{taken:%Y%m%dT%H%M%SZ}.jpg"
        if path.exists():
            return Outcome.THERE
        _write_whole(path, content)
        return Outcome.SAVED

    def note(self, day: date, hour: int, alerts: frozenset[str]) -> DayRecord:
        """Add one look-up of the alerts to a day's record.

        A record that can't be read is left as it is, which keeps the day.

        Args:
            day: The UTC day.
            hour: The UTC hour of the look-up.
            alerts: The alerts in effect then.

        Returns:
            The day's record with the look-up added.

        Raises:
            OSError: If the store refuses the read or the write.
            StorageNotMountedError: If the store isn't attached.
            ValueError: If the record there is damaged.
        """
        require_marker(self._store, self._marker)
        path = self.root / day.isoformat() / RECORD
        try:
            before = read_record(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            before = DayRecord()
        after = before.checked(hour, alerts)
        if after != before:
            _write_whole(path, after.to_json().encode())
        return after

    def ordinary_days(self, today: date, keep_days: int, most: int) -> list[date]:
        """List the old days without a flood alert, whose pictures may go.

        Args:
            today: The current UTC day.
            keep_days: How many days all pictures are kept, at least 1.
            most: The most days to list.

        Returns:
            The days, oldest first.

        Raises:
            ValueError: If `keep_days` is under 1.
            OSError: If the store refuses.
            StorageNotMountedError: If the store isn't attached.
        """
        oldest = _oldest_kept(today, keep_days)
        require_marker(self._store, self._marker)
        if not self.root.is_dir():
            return []
        days: list[date] = []
        for folder in sorted(self.root.iterdir()):
            if len(days) >= most:
                break
            day = _day_of(folder.name)
            if day is not None and day < oldest and _is_ordinary(folder):
                days.append(day)
        return days

    def delete_day(self, day: date, today: date, keep_days: int) -> bool:
        """Delete one day's pictures, if it is old and its record says that it may go.

        The record goes last. A delete that stops half way then leaves a day that is still known
        to be ordinary, and the next one finishes it.

        Args:
            day: The day.
            today: The current UTC day.
            keep_days: How many days all pictures are kept, at least 1.

        Returns:
            Whether it was deleted.

        Raises:
            ValueError: If `keep_days` is under 1.
            OSError: If the store refuses.
            StorageNotMountedError: If the store isn't attached.
        """
        oldest = _oldest_kept(today, keep_days)
        require_marker(self._store, self._marker)
        folder = self.root / day.isoformat()
        if day >= oldest or not _is_ordinary(folder):
            return False
        for entry in sorted(folder.iterdir()):
            if entry.name == RECORD:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        (folder / RECORD).unlink()
        folder.rmdir()
        # Logged here, because the caller may have stopped waiting.
        log.info("camera archive: deleted the ordinary day %s", day)
        return True


def _oldest_kept(today: date, keep_days: int) -> date:
    """Give the first day that is always kept. Days before it may go.

    Raises:
        ValueError: If `keep_days` is under 1.
    """
    if keep_days < 1:
        raise ValueError(f"keep_days must be at least 1, got {keep_days}")
    return today - timedelta(days=keep_days)


def _day_of(name: str) -> date | None:
    """Read a folder's name as a day. Nothing else in the root has such a name."""
    try:
        day = date.fromisoformat(name)
    except ValueError:
        return None
    return day if day.isoformat() == name else None


def _is_ordinary(folder: Path) -> bool:
    """Whether a day's record says that it may go. One that can't be read keeps the day."""
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        return read_record((folder / RECORD).read_text(encoding="utf-8")).ordinary
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as err:
        log.warning("camera archive: %s is kept, its record can't be read: %r", folder.name, err)
        return False
