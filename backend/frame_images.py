"""The work the image routes do on a frame's bytes: caching, shrinking and measuring.

The published frames are PNGs of up to about 1 MB, and a loop on the map asks
for 31 of them. Measured on 2027-01-01, the same pixels as lossless WebP took
29 to 42 % fewer bytes and 0.15 to 1 s to encode, so a frame is encoded once in
a worker thread and the copy is kept.
"""

from __future__ import annotations

import asyncio
import io
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Generic, TypeVar

import numpy as np
from PIL import Image

V = TypeVar("V")

# A smaller PNG arrives in well under a tenth of a second as it is.
WEBP_MIN_BYTES = 50_000
# Pillow's effort setting, 0 to 6. Above 2 the encode time grows several times
# over for a few percent fewer bytes.
WEBP_METHOD = 2
# Alpha at or below this is an unpainted pixel, out of 255.
PAINTED_ALPHA = 10

# Its own pool, so encoding never holds the threads the storage reads need.
_ENCODERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="frame-encode")


class SizedLru(Generic[V]):
    """A least-recently-used cache bounded by the total size of its values."""

    def __init__(self, max_size: int) -> None:
        """Make an empty cache.

        Args:
            max_size: The most the values may add up to, in the caller's unit.

        Raises:
            ValueError: If max_size is not positive.
        """
        if max_size <= 0:
            raise ValueError(f"max_size must be positive, got {max_size}")
        self.max_size = max_size
        self.total = 0
        self._items: OrderedDict[str, tuple[V, int]] = OrderedDict()

    def get(self, key: str) -> V | None:
        """Return a value and mark it as just used, or None when it isn't held."""
        item = self._items.get(key)
        if item is None:
            return None
        self._items.move_to_end(key)
        return item[0]

    def put(self, key: str, value: V, size: int = 1) -> None:
        """Keep a value, dropping the least recently used ones to make room.

        A value larger than the whole cache is not kept.

        Args:
            key: The value's key. A value already under it is replaced.
            value: The value.
            size: What it counts toward max_size.

        Raises:
            ValueError: If size is negative.
        """
        if size < 0:
            raise ValueError(f"size must not be negative, got {size}")
        old = self._items.pop(key, None)
        if old is not None:
            self.total -= old[1]
        if size > self.max_size:
            return
        self._items[key] = (value, size)
        self.total += size
        while self.total > self.max_size:
            _, (_, dropped) = self._items.popitem(last=False)
            self.total -= dropped

    def clear(self) -> None:
        """Drop every value."""
        self._items.clear()
        self.total = 0

    def __contains__(self, key: object) -> bool:
        """Whether a key is held, without marking it as used."""
        return key in self._items

    def __len__(self) -> int:
        """Return how many values are held."""
        return len(self._items)


def encode_webp(png: bytes) -> bytes | None:
    """Encode a frame as lossless WebP.

    Args:
        png: The published frame.

    Returns:
        The WebP bytes, or None when they would be no smaller, when the PNG
        carries color information that WebP would drop and the browser would
        then draw in other colors, or when the frame cannot be decoded.
    """
    try:
        with Image.open(io.BytesIO(png)) as im:
            im.load()
            if "icc_profile" in im.info or "gamma" in im.info:
                return None
            rgba = im.convert("RGBA")
        out = io.BytesIO()
        # `exact` keeps the colors under transparent pixels, so the two forms
        # of a frame hold the same bytes and the map's readout agrees on both.
        rgba.save(out, "WEBP", lossless=True, exact=True, method=WEBP_METHOD)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    small = out.getvalue()
    return small if len(small) < len(png) else None


async def encode_webp_async(png: bytes) -> bytes | None:
    """Run encode_webp in the encoding pool and return its result."""
    return await asyncio.get_running_loop().run_in_executor(_ENCODERS, encode_webp, png)


def painted_share(image: bytes) -> float:
    """Return the share of a frame's pixels that are painted, from 0 to 1.

    Args:
        image: The frame, as PNG or WebP.

    Returns:
        The share, or 0 for a frame that cannot be decoded.
    """
    try:
        with Image.open(io.BytesIO(image)) as im:
            alpha = np.asarray(im.convert("RGBA").getchannel("A"))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return 0.0
    return float(np.count_nonzero(alpha > PAINTED_ALPHA)) / alpha.size if alpha.size else 0.0
