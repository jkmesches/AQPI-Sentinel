"""Get the published composites ready before anyone opens the map.

Every new composite frame is read off the mount once, encoded as lossless WebP
and measured for the activity bars, so the map's first request for it is
answered from memory. It runs only where the published tree is mounted: reading
a file there costs milliseconds, and nothing is asked of a slow web origin.

Frames read here are not archived. The archive keeps what the checks and the
map's readers asked for, and this asks for everything.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

from . import frame_images, fs_products
from .api.routes import upstream
from .config import PRODUCTS

if TYPE_CHECKING:
    from .checks.transports import CheckContext

log = logging.getLogger(__name__)

# The fast composites publish every 120 s, so a new frame waits half a cycle
# at most.
INTERVAL_S = 60.0
# How many frames are remembered as done, a few times what is published at once.
REMEMBERED = 5_000


class FrameWarmer:
    """Reads, encodes and measures each new composite frame, one at a time."""

    def __init__(self, ctx: CheckContext, interval_s: float = INTERVAL_S) -> None:
        """Make a warmer that has done nothing yet.

        Args:
            ctx: The app's check context, which the manifest reads take.
            interval_s: How long to rest between sweeps, in seconds.

        Raises:
            ValueError: If interval_s is not positive.
        """
        if not interval_s > 0:
            raise ValueError(f"interval_s must be positive, got {interval_s}")
        self._ctx = ctx
        self._interval_s = interval_s
        self._task: asyncio.Task[None] | None = None
        # Remembered apart from the cache itself, so a frame the cache had no
        # room for is not encoded again at every sweep.
        self._done: frame_images.SizedLru[bool] = frame_images.SizedLru(REMEMBERED)

    def start(self) -> None:
        """Start sweeping, where the published tree is mounted."""
        if not fs_products.available():
            log.info("frame warming off: the published tree is not mounted")
            return
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="frame-warm")

    async def stop(self) -> None:
        """Stop sweeping and wait until the current frame is let go."""
        if self._task is None:
            return
        _ = self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        """Sweep until cancelled."""
        while True:  # service loop
            n = await self.sweep()
            if n:
                log.debug("frame warming: %d new frames", n)
            await asyncio.sleep(self._interval_s)

    async def sweep(self) -> int:
        """Warm every frame that is new since the last sweep.

        The sweep ends early when the mount doesn't answer in time.

        Returns:
            How many frames were warmed.
        """
        n = 0
        for product_id in PRODUCTS:
            try:
                n += await self._warm_product(product_id)
            except TimeoutError:
                log.warning(
                    "frame warming: the mount doesn't answer, trying again in %g s",
                    self._interval_s,
                )
                return n
            except Exception as e:  # noqa: BLE001  one product must not stop the others
                log.debug("frame warming: %s: %r", product_id, e)
        return n

    async def _warm_product(self, product_id: str) -> int:
        """Warm one product's new frames, newest first, and count them."""
        n = 0
        for source, key in reversed(await upstream.published_frames(self._ctx, product_id)):
            if key in self._done:
                continue
            frame = await fs_products.read_image(source)
            if frame.status_code != 200:
                # Not remembered, since the file may be there next time.
                continue
            await upstream.warm_frame(key, frame.content)
            self._done.put(key, True)
            n += 1
        return n
