"""The pictures the map plays: which frame a request gets, in which form, and how it is kept.

Run with:

    python -m pytest validation_tests/test_map_frames.py

The published tree is a fake manifest and a fake folder of PNGs, so a model run can overwrite its
files in the middle of a test.
"""

from __future__ import annotations

import asyncio
import io
import os
import sys
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi import HTTPException, Response
from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SENTINEL_DB_URL", "postgresql://unused/unused")

import backend.checks  # noqa: E402, F401  path set up above, and it must precede the routes
from backend import config, frame_images, frame_warm, fs_products  # noqa: E402  path set up above
from backend.api.routes import upstream  # noqa: E402  path set up above
from backend.storage_io import StorageIO  # noqa: E402  path set up above

TIMEOUT_S = 20
WEBP = {"accept": "image/webp,image/png"}
NOWCAST = "comp_now"
OBSERVED = "comp_ref"


def png(seed: int, size: int = 200, info: PngImagePlugin.PngInfo | None = None) -> bytes:
    """Return a PNG of noise with soft edges, big enough to be worth encoding."""
    rng = np.random.default_rng(seed)
    # Few enough colors that either format can compress it, as a color table gives.
    pixels = rng.integers(0, 6, (size, size, 4), dtype=np.uint8) * 51
    out = io.BytesIO()
    Image.fromarray(pixels, "RGBA").save(out, "PNG", pnginfo=info, compress_level=1)
    return out.getvalue()


class Tree:
    """A fake published tree: one manifest and one folder of frames."""

    def __init__(self) -> None:
        """Start with no steps and no files."""
        self.steps: list[dict[str, str]] = []
        self.files: dict[str, bytes] = {}
        self.reads: list[str] = []
        self.manifest_error: Exception | None = None

    def publish(self, minutes: list[int], seed: int) -> None:
        """Publish a run whose frames are valid at these minutes past 12:00."""
        self.steps = [
            {"imageName": f"1200_{m:02d}.png", "timestamp": f"2027-01-01T12:{m:02d}:00"}
            for m in minutes
        ]
        self.files = {s["imageName"]: png(seed + i) for i, s in enumerate(self.steps)}

    async def read_steps(self, _product: str) -> list[dict[str, str]]:
        """Stand in for fs_products.read_steps."""
        if self.manifest_error is not None:
            raise self.manifest_error
        return list(self.steps)

    async def read_image(self, source: str) -> fs_products.FsResponse:
        """Stand in for fs_products.read_image."""
        name = source.rsplit("/", 1)[-1]
        self.reads.append(name)
        body = self.files.get(name)
        return fs_products.FsResponse(404) if body is None else fs_products.FsResponse(200, body)


@pytest.fixture
def tree(monkeypatch: pytest.MonkeyPatch) -> Iterator[Tree]:
    """Mount a fake tree under empty caches."""
    fake = Tree()
    for name in ("_INFLIGHT", "_NEG_CACHE", "_PD_CACHE", "_PD_READS", "_WEBP_TASKS"):
        monkeypatch.setattr(upstream, name, {})
    for name in ("_IMAGE_CACHE", "_WEBP_CACHE", "_WEBP_SKIP", "_activity_cache"):
        monkeypatch.setattr(upstream, name, frame_images.SizedLru(50_000_000))
    monkeypatch.setattr(upstream, "_PD_MOUNT_TTL_S", 0.0)
    monkeypatch.setattr(upstream, "SETTINGS", replace(config.SETTINGS, archive_enabled=False))
    monkeypatch.setattr(fs_products, "available", lambda: True)
    monkeypatch.setattr(fs_products, "read_steps", fake.read_steps)
    monkeypatch.setattr(fs_products, "read_image", fake.read_image)
    return fake


def context() -> Any:
    """Return a check context no test reaches through."""
    return SimpleNamespace()


def request(headers: dict[str, str] | None = None) -> Any:
    """Return a request to an app without a database."""
    state = SimpleNamespace(context=context(), store=None)
    return SimpleNamespace(headers=headers or {}, app=SimpleNamespace(state=state))


async def frame(
    product: str, step: int, ts: str | None = None, headers: dict[str, str] | None = None
) -> Response:
    """Ask the map's route for one frame."""
    return await asyncio.wait_for(
        upstream.product_image_by_step(product, step, request(headers), ts=ts), TIMEOUT_S
    )


async def settle() -> None:
    """Wait for the background encoding."""
    await asyncio.wait_for(asyncio.gather(*upstream._WEBP_TASKS.values()), TIMEOUT_S)


def pixels(body: bytes) -> np.ndarray[Any, Any]:
    """Return a picture's RGBA values."""
    return np.asarray(Image.open(io.BytesIO(body)).convert("RGBA"))


# ---- which frame


def test_a_time_finds_its_frame_after_the_window_moves(tree: Tree) -> None:
    """The page's index is a frame behind by then, and the time is not."""
    tree.publish([0, 2, 4], seed=0)
    wanted = tree.files["1200_04.png"]
    tree.publish([2, 4, 6], seed=10)
    tree.files["1200_04.png"] = wanted
    got = asyncio.run(frame(OBSERVED, 2, ts="2027-01-01T12:04:00"))
    assert got.body == wanted
    assert got.headers["x-step"] == "1"


def test_a_time_no_longer_listed_is_a_404(tree: Tree) -> None:
    """Serving whatever holds the index now would show a picture under the wrong time."""
    tree.publish([2, 4], seed=0)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(frame(OBSERVED, 0, ts="2027-01-01T12:00:00"))
    assert caught.value.status_code == 404


@pytest.mark.parametrize(("step", "index"), [(0, 0), (1, 1), (-1, 1), (-2, 0)])
def test_without_a_time_the_index_decides(step: int, index: int) -> None:
    """A negative index counts from the newest."""
    steps: list[dict[str, Any]] = [{"timestamp": "a"}, {"timestamp": "b"}]
    assert upstream._step_index(steps, step, None) == index


@pytest.mark.parametrize("step", [2, -3])
def test_an_index_out_of_range_needs_a_time(step: int) -> None:
    """With a time the index is only a hint."""
    steps: list[dict[str, Any]] = [{"timestamp": "a"}, {"timestamp": "b"}]
    with pytest.raises(HTTPException) as caught:
        _ = upstream._step_index(steps, step, None)
    assert caught.value.status_code == 400
    assert upstream._step_index(steps, step, "b") == 1


# ---- forecasts that reuse their names


def test_a_new_nowcast_replaces_the_old_one_under_the_same_name(tree: Tree) -> None:
    """Each run forecasts the same minutes again and overwrites the files."""

    async def two_runs() -> tuple[bytes, bytes]:
        tree.publish([0, 2, 4], seed=0)
        first = await frame(NOWCAST, 2, ts="2027-01-01T12:04:00")
        tree.publish([2, 4, 6], seed=10)
        second = await frame(NOWCAST, 1, ts="2027-01-01T12:04:00")
        return bytes(first.body), bytes(second.body)

    first, second = asyncio.run(two_runs())
    assert first != second
    assert second == tree.files["1200_04.png"]


def test_the_archive_is_not_asked_for_a_rewritten_frame(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It finds frames by name, so it would answer with an older run's."""

    async def lookup(*_: object) -> tuple[bytes, str]:
        return b"an older run", "image/png"

    async def save(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(upstream, "SETTINGS", replace(config.SETTINGS, archive_enabled=True))
    monkeypatch.setattr(upstream, "_archive_lookup", lookup)
    monkeypatch.setattr(upstream, "_archive_save", save)
    tree.publish([0], seed=0)
    req = request()
    req.app.state.store = SimpleNamespace(pool=object())
    got = asyncio.run(upstream.product_image_by_step(NOWCAST, 0, req))
    assert got.body == tree.files["1200_00.png"]


def test_the_step_list_names_each_picture(tree: Tree) -> None:
    """A page keeps a frame by this name, so a new run must change it."""

    async def names(product: str) -> list[Any]:
        out: Any = await upstream.product_steps(product, request())
        return [s["frame"] for s in out["steps"]]

    tree.publish([0, 2], seed=0)
    nowcast, observed = asyncio.run(names(NOWCAST)), asyncio.run(names(OBSERVED))
    tree.publish([2, 4], seed=10)
    assert nowcast[1] != asyncio.run(names(NOWCAST))[0]
    assert observed[1] == asyncio.run(names(OBSERVED))[0] == "1200_02.png"


def test_a_run_published_again_for_the_same_window_is_a_new_picture(tree: Tree) -> None:
    """The times and the names are the same, and only the manifest's write time differs."""

    async def load() -> tuple[str, bytes]:
        listed: Any = await upstream.product_steps(NOWCAST, request())
        got = await frame(NOWCAST, 1, ts="2027-01-01T12:02:00")
        return listed["steps"][1]["frame"], bytes(got.body)

    seen = []
    for run in (1, 2):
        tree.publish([0, 2, 4], seed=10 * run)
        tree.steps = [{**s, fs_products.WRITTEN: str(run)} for s in tree.steps]
        seen.append(asyncio.run(load()))
    assert seen[0][0] != seen[1][0]
    assert seen[1][1] == tree.files["1200_02.png"] != seen[0][1]


def test_a_manifest_says_when_it_was_written(tmp_path: Path) -> None:
    path = tmp_path / "details.json"
    _ = path.write_text('{"steps": [{"timestamp": "b"}, {"timestamp": "a"}]}')
    os.utime(path, ns=(5, 1_234_567_890_123))
    steps = fs_products._read_steps_blocking(str(path))
    assert [s["timestamp"] for s in steps] == ["a", "b"]
    assert {s[fs_products.WRITTEN] for s in steps} == {"1234567890123"}


def test_one_step_without_a_time_leaves_the_others_alone(tree: Tree) -> None:
    """It sorts first, where the run used to be read from."""
    tree.publish([0, 2], seed=0)
    tree.steps = [{"imageName": "1200_09.png"}, *tree.steps]
    got = asyncio.run(frame(NOWCAST, 2, ts="2027-01-01T12:02:00"))
    assert got.body == tree.files["1200_02.png"]
    out: Any = asyncio.run(upstream.product_steps(NOWCAST, request()))
    assert None not in [s["frame"] for s in out["steps"]]


def test_a_frame_is_found_by_its_name_where_two_share_a_time(tree: Tree) -> None:
    tree.publish([0, 2], seed=0)
    tree.steps.append({"imageName": "1200_02b.png", "timestamp": "2027-01-01T12:02:00"})
    tree.files["1200_02b.png"] = png(7)

    async def ask(step: int, name: str) -> bytes:
        got = await upstream.product_image_by_step(
            OBSERVED, step, request(), ts="2027-01-01T12:02:00", frame=name
        )
        return bytes(got.body)

    for step in (0, 1, 2, 9):
        assert asyncio.run(ask(step, "1200_02b.png")) == tree.files["1200_02b.png"]
    gone = asyncio.run(ask(0, "1200_02.png@an older run"))
    assert gone == tree.files["1200_02.png"], "the time finds the run's own"


@pytest.mark.parametrize(("product", "saves"), [(NOWCAST, 0), (OBSERVED, 2)])
def test_a_page_archives_only_frames_written_once(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, product: str, saves: int
) -> None:
    """Each run of a forecast would add its whole window under the same names."""
    saved: list[str] = []

    async def lookup(*_: object) -> None:
        return None

    async def save(*_: object, source: str, **__: object) -> None:
        saved.append(source)

    monkeypatch.setattr(upstream, "SETTINGS", replace(config.SETTINGS, archive_enabled=True))
    monkeypatch.setattr(upstream, "_archive_lookup", lookup)
    monkeypatch.setattr(upstream, "_archive_save", save)
    tree.publish([0, 2], seed=0)
    req = request()
    req.app.state.store = SimpleNamespace(pool=object())

    async def both() -> None:
        for step in (0, 1):
            _ = await upstream.product_image_by_step(product, step, req)
        await asyncio.sleep(0)

    asyncio.run(both())
    assert len(saved) == saves


def test_a_half_written_frame_is_asked_for_again_soon(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(upstream, "_time_mod", SimpleNamespace(monotonic=lambda: clock[0]))
    tree.publish([0], seed=0)
    whole = tree.files.pop("1200_00.png")
    with pytest.raises(HTTPException):
        asyncio.run(frame(OBSERVED, 0))
    tree.files["1200_00.png"] = whole
    with pytest.raises(HTTPException, match="negative-cached"):
        asyncio.run(frame(OBSERVED, 0))
    clock[0] += 5.1
    assert asyncio.run(frame(OBSERVED, 0)).body == whole


def test_the_notes_on_missing_frames_do_not_add_up(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upstream, "_NEG_MAX", 10)
    for n in range(50):
        upstream._note_missing(f"frame {n}", -1.0)
    upstream._note_missing("still missing", 60.0)
    assert len(upstream._NEG_CACHE) <= 10
    assert "still missing" in upstream._NEG_CACHE


def test_a_forecast_step_without_a_time_has_no_name(tree: Tree) -> None:
    """The list still loads, and the picture is refused."""
    tree.steps = [{"imageName": "a.png"}]
    out: Any = asyncio.run(upstream.product_steps(NOWCAST, request()))
    assert out["steps"][0]["frame"] is None
    with pytest.raises(HTTPException) as caught:
        asyncio.run(frame(NOWCAST, 0))
    assert caught.value.status_code == 502


def test_the_nowcast_and_cosmos_are_the_rewritten_products() -> None:
    """The published tree showed these five being overwritten on 2027-01-01."""
    assert {p for p in config.PRODUCTS if config.is_rewritten(p)} == {
        "comp_now",
        "water_level",
        "water_depth",
        "max_water_level",
        "max_water_depth",
    }


# ---- the step list


def test_a_hung_mount_costs_one_read_and_a_short_wait(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Frames that are in memory are still served, from the list read before."""
    monkeypatch.setattr(upstream, "_PD_PATIENCE_S", 0.05)
    tree.publish([0], seed=0)
    reads = 0

    async def run() -> None:
        _ = await frame(OBSERVED, 0)
        answer = asyncio.Event()

        async def hang(_product: str) -> list[dict[str, str]]:
            nonlocal reads
            reads += 1
            _ = await asyncio.wait_for(answer.wait(), TIMEOUT_S)
            return tree.steps

        monkeypatch.setattr(fs_products, "read_steps", hang)
        got = await asyncio.wait_for(asyncio.gather(*(frame(OBSERVED, 0) for _ in range(12))), 2)
        assert all(g.body == tree.files["1200_00.png"] for g in got)
        assert reads == 1
        answer.set()
        _ = await asyncio.gather(*upstream._PD_READS.values())

    asyncio.run(run())


def test_a_list_is_kept_for_a_while(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(upstream, "_PD_MOUNT_TTL_S", 15.0)
    monkeypatch.setattr(upstream, "_time_mod", SimpleNamespace(monotonic=lambda: clock[0]))

    async def count() -> int:
        out: Any = await upstream.product_steps(OBSERVED, request())
        return int(out["n"])

    tree.publish([0], seed=0)
    assert asyncio.run(count()) == 1
    tree.publish([0, 2], seed=0)
    clock[0] += 14.9
    assert asyncio.run(count()) == 1
    clock[0] += 0.2
    assert asyncio.run(count()) == 2


@pytest.mark.parametrize("text", ["[1, 2]", '{"steps": ["a"]}', '{"steps": 5}', "{"])
def test_a_manifest_of_another_shape_falls_back_on_the_old_list(
    tree: Tree, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str
) -> None:
    path = tmp_path / "details.json"
    _ = path.write_text(text)
    tree.publish([0], seed=0)
    _ = asyncio.run(frame(OBSERVED, 0))

    async def misshapen(_product: str) -> list[dict[str, Any]]:
        return fs_products._read_steps_blocking(str(path))

    monkeypatch.setattr(fs_products, "read_steps", misshapen)
    assert asyncio.run(frame(OBSERVED, 0)).body == tree.files["1200_00.png"]
    upstream._PD_CACHE.clear()
    with pytest.raises(HTTPException) as caught:
        _ = asyncio.run(frame(OBSERVED, 0))
    assert caught.value.status_code == 502


@pytest.mark.parametrize(("mounted", "widest"), [(True, 4), (False, 1)])
def test_activity_reads_a_few_frames_at_once_and_one_from_radarca(
    monkeypatch: pytest.MonkeyPatch, mounted: bool, widest: int
) -> None:
    monkeypatch.setattr(fs_products, "available", lambda: mounted)
    now = most = 0

    async def measure() -> float:
        nonlocal now, most
        now += 1
        most = max(most, now)
        for _ in range(3):
            await asyncio.sleep(0)
        now -= 1
        return 0.5

    assert asyncio.run(upstream._measure_all([measure] * 20)) == [0.5] * 20
    assert most == widest


def test_a_list_past_its_age_is_read_again_before_answering(tree: Tree) -> None:
    """The first visitor in an hour must not be given an hour-old list."""
    tree.publish([0], seed=0)
    asyncio.run(frame(OBSERVED, 0))
    tree.publish([30], seed=5)
    got = asyncio.run(frame(OBSERVED, 0))
    assert got.headers["x-scan-ts"] == "2027-01-01T12:30:00"


def test_a_failed_list_read_falls_back_on_the_old_list(tree: Tree) -> None:
    """A wedged mount leaves the map slightly behind, and not blank."""
    tree.publish([0], seed=0)
    asyncio.run(frame(OBSERVED, 0))
    tree.manifest_error = TimeoutError()
    assert asyncio.run(frame(OBSERVED, 0)).status_code == 200


def test_a_failed_list_read_with_nothing_kept_is_an_error(tree: Tree) -> None:
    """There is nothing to show yet."""
    tree.manifest_error = TimeoutError()
    with pytest.raises(HTTPException) as caught:
        asyncio.run(frame(OBSERVED, 0))
    assert caught.value.status_code == 504


# ---- WebP


def test_a_browser_that_reads_webp_gets_the_same_pixels_in_fewer_bytes(tree: Tree) -> None:
    """Colors under transparent pixels count, since the readout compares them."""
    tree.publish([0], seed=0)

    async def twice() -> tuple[Response, Response, Response]:
        first = await frame(OBSERVED, 0, headers=WEBP)
        await settle()
        return first, await frame(OBSERVED, 0, headers=WEBP), await frame(OBSERVED, 0)

    first, second, plain = asyncio.run(twice())
    assert [r.media_type for r in (first, second, plain)] == [
        "image/png",
        "image/webp",
        "image/png",
    ]
    assert len(second.body) < len(first.body)
    assert np.array_equal(pixels(bytes(second.body)), pixels(bytes(first.body)))
    assert all(r.headers["vary"] == "Accept" for r in (first, second, plain))


def test_one_frame_is_encoded_once(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """Several pages opening at once ask for the same frame."""
    calls: list[int] = []
    real = frame_images.encode_webp

    def counted(body: bytes) -> bytes | None:
        calls.append(len(body))
        return real(body)

    monkeypatch.setattr(frame_images, "encode_webp", counted)
    tree.publish([0], seed=0)

    async def crowd() -> None:
        _ = await asyncio.gather(*(frame(OBSERVED, 0, headers=WEBP) for _ in range(8)))
        await settle()
        _ = await frame(OBSERVED, 0, headers=WEBP)

    asyncio.run(crowd())
    assert len(calls) == 1


def test_a_frame_with_no_gain_is_not_tried_again(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise each request for it would spend up to a second of processor time."""
    calls: list[int] = []

    def no_gain(body: bytes) -> bytes | None:
        calls.append(len(body))
        return None

    monkeypatch.setattr(frame_images, "encode_webp", no_gain)
    tree.publish([0], seed=0)

    async def twice() -> Response:
        _ = await frame(OBSERVED, 0, headers=WEBP)
        await settle()
        again = await frame(OBSERVED, 0, headers=WEBP)
        await settle()
        return again

    assert asyncio.run(twice()).media_type == "image/png"
    assert len(calls) == 1


def test_a_burst_past_the_queue_is_served_as_png(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The encoding may fall behind, and the frames may not."""
    monkeypatch.setattr(upstream, "_WEBP_MAX_WAITING", 1)
    tree.publish([0, 2, 4], seed=0)

    async def burst() -> int:
        got = await asyncio.gather(*(frame(OBSERVED, i, headers=WEBP) for i in range(3)))
        waiting = len(upstream._WEBP_TASKS)
        await settle()
        assert all(r.media_type == "image/png" for r in got)
        return waiting

    assert asyncio.run(burst()) == 1


def test_encoding_declines_what_it_would_change() -> None:
    """A color profile is dropped by the encoder, and the browser would then draw other colors."""
    gamma = PngImagePlugin.PngInfo()
    gamma.add(b"gAMA", (45455).to_bytes(4, "big"))
    assert frame_images.encode_webp(png(1)) is not None
    assert frame_images.encode_webp(png(1, info=gamma)) is None
    assert frame_images.encode_webp(b"not a picture") is None
    assert frame_images.encode_webp(png(1)[:400]) is None


# ---- activity


def test_activity_is_measured_off_the_event_loop(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decoding 31 composites on the loop held up every other answer."""
    threads: set[int] = set()
    real = frame_images.painted_share

    def noted(body: bytes) -> float:
        threads.add(threading.get_ident())
        return real(body)

    monkeypatch.setattr(frame_images, "painted_share", noted)
    tree.publish([0, 2, 4, 6, 8, 10], seed=0)
    out: Any = asyncio.run(upstream.step_activity(request(), product_id=OBSERVED))
    assert threading.get_ident() not in threads
    assert [s["ts"] for s in out["steps"]] == [s["timestamp"] for s in tree.steps]
    want = [real(tree.files[s["imageName"]]) for s in tree.steps]
    assert [s["activity"] for s in out["steps"]] == want


def test_painted_share_counts_what_is_painted() -> None:
    """Alpha up to 10 is an unpainted pixel."""
    pixels_ = np.zeros((2, 4, 4), dtype=np.uint8)
    pixels_[0, 0, 3], pixels_[0, 1, 3] = 10, 11
    out = io.BytesIO()
    Image.fromarray(pixels_, "RGBA").save(out, "PNG")
    assert frame_images.painted_share(out.getvalue()) == 1 / 8
    assert frame_images.painted_share(b"not a picture") == 0.0


# ---- warming


def test_warming_gets_each_frame_ready_once(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second sweep reads only what was published since."""
    monkeypatch.setattr(frame_warm, "PRODUCTS", {OBSERVED: {}})
    tree.publish([0, 2], seed=0)

    async def two_sweeps() -> tuple[int, int, Response]:
        warmer = frame_warm.FrameWarmer(context())
        first = await warmer.sweep()
        kept = dict(tree.files)
        tree.publish([2, 4], seed=10)
        tree.files["1200_02.png"] = kept["1200_02.png"]
        second = await warmer.sweep()
        return first, second, await frame(OBSERVED, 1, headers=WEBP)

    first, second, got = asyncio.run(asyncio.wait_for(two_sweeps(), TIMEOUT_S))
    assert (first, second) == (2, 1)
    assert tree.reads == ["1200_02.png", "1200_00.png", "1200_04.png"]
    assert got.media_type == "image/webp"
    assert len(upstream._activity_cache) == 3


def test_warming_takes_a_new_run_of_a_forecast(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    """The names are the same, and the pictures are not."""
    monkeypatch.setattr(frame_warm, "PRODUCTS", {NOWCAST: {}})

    async def two_sweeps() -> tuple[int, int]:
        warmer = frame_warm.FrameWarmer(context())
        tree.publish([0, 2], seed=0)
        first = await warmer.sweep()
        tree.publish([2, 4], seed=10)
        return first, await warmer.sweep()

    assert asyncio.run(two_sweeps()) == (2, 2)


def test_warming_goes_on_past_a_broken_product_and_a_missing_file(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The missing file is tried again at the next sweep."""
    monkeypatch.setattr(frame_warm, "PRODUCTS", {"no_such_product": {}, OBSERVED: {}})
    tree.publish([0, 2], seed=0)
    late = tree.files.pop("1200_00.png")

    async def two_sweeps() -> tuple[int, int]:
        warmer = frame_warm.FrameWarmer(context())
        first = await warmer.sweep()
        tree.files["1200_00.png"] = late
        return first, await warmer.sweep()

    assert asyncio.run(two_sweeps()) == (1, 1)


def test_a_sweep_ends_at_a_mount_that_does_not_answer(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(frame_warm, "PRODUCTS", {OBSERVED: {}, NOWCAST: {}})
    tree.publish([0, 2], seed=0)
    asked: list[str] = []

    async def hang(source: str) -> fs_products.FsResponse:
        asked.append(source)
        raise TimeoutError

    monkeypatch.setattr(fs_products, "read_image", hang)
    assert asyncio.run(frame_warm.FrameWarmer(context()).sweep()) == 0
    assert len(asked) == 1


def test_a_small_frame_is_kept_as_it_is_when_warmed(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It isn't worth encoding, and the next request should not read it again."""
    monkeypatch.setattr(frame_warm, "PRODUCTS", {OBSERVED: {}})
    tree.publish([0], seed=0)
    tree.files["1200_00.png"] = png(0, size=20)

    async def run() -> Response:
        _ = await frame_warm.FrameWarmer(context()).sweep()
        return await frame(OBSERVED, 0, headers=WEBP)

    got = asyncio.run(run())
    assert got.body == tree.files["1200_00.png"]
    assert len(tree.reads) == 1
    assert not upstream._WEBP_TASKS
    assert len(upstream._WEBP_CACHE) == 0
    assert got.headers["cache-control"] == "public, max-age=30"


def test_the_trees_reads_have_threads_of_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A mount that hangs must not use up asyncio's."""
    monkeypatch.setattr(fs_products, "TREE_IO", StorageIO(1, 1))
    monkeypatch.setattr(fs_products, "FS_TIMEOUT_S", 0.05)
    answer = threading.Event()

    async def run() -> str:
        for _ in range(3):
            with pytest.raises(TimeoutError):
                _ = await fs_products._bounded(answer.wait, TIMEOUT_S)
        return await asyncio.wait_for(asyncio.to_thread(lambda: "free"), TIMEOUT_S)

    try:
        assert asyncio.run(run()) == "free"
        assert fs_products.TREE_IO.in_flight <= 1
    finally:
        answer.set()


def test_the_warmer_starts_only_on_a_mount_and_stops(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a mount it would load a slow web origin with requests nobody made."""
    monkeypatch.setattr(frame_warm, "PRODUCTS", {OBSERVED: {}})
    tree.publish([0], seed=0)

    async def run(mounted: bool) -> int:
        monkeypatch.setattr(fs_products, "available", lambda: mounted)
        warmer = frame_warm.FrameWarmer(context(), interval_s=0.01)
        warmer.start()
        async with asyncio.timeout(TIMEOUT_S):
            while mounted and not tree.reads:  # noqa: ASYNC110  bounded by the timeout above
                await asyncio.sleep(0.01)
            await warmer.stop()
            await warmer.stop()
        return len(tree.reads)

    assert asyncio.run(run(False)) == 0
    assert asyncio.run(run(True)) == 1


@pytest.mark.parametrize("interval", [0, -1, float("nan")])
def test_the_warmer_needs_a_rest_between_sweeps(interval: float) -> None:
    """With none it would never let go of the event loop."""
    with pytest.raises(ValueError, match="interval_s"):
        _ = frame_warm.FrameWarmer(context(), interval_s=interval)


# ---- the cache


def test_the_cache_drops_the_least_recently_used_to_make_room() -> None:
    """Reading a value counts as use."""
    lru: frame_images.SizedLru[str] = frame_images.SizedLru(10)
    lru.put("a", "A", 4)
    lru.put("b", "B", 4)
    assert lru.get("a") == "A"
    lru.put("c", "C", 4)
    assert ("a" in lru, "b" in lru, "c" in lru) == (True, False, True)
    assert lru.total == 8


def test_the_cache_counts_a_replaced_value_once() -> None:
    """A miscount would shrink the cache a little at each replacement."""
    lru: frame_images.SizedLru[str] = frame_images.SizedLru(10)
    lru.put("a", "A", 4)
    lru.put("a", "A2", 6)
    assert (lru.get("a"), lru.total, len(lru)) == ("A2", 6, 1)
    lru.clear()
    assert (lru.get("a"), lru.total, len(lru)) == (None, 0, 0)


def test_a_value_larger_than_the_cache_is_not_kept() -> None:
    """It would push out everything else and then itself."""
    lru: frame_images.SizedLru[str] = frame_images.SizedLru(10)
    lru.put("a", "A", 4)
    lru.put("big", "B", 11)
    assert ("a" in lru, "big" in lru) == (True, False)


def test_the_cache_refuses_sizes_that_make_no_sense() -> None:
    """A negative size would let the cache grow without end."""
    with pytest.raises(ValueError, match="max_size"):
        _ = frame_images.SizedLru(0)
    with pytest.raises(ValueError, match="size"):
        frame_images.SizedLru(10).put("a", "A", -1)


# ---- files caught while they are written


def test_a_half_written_png_is_refused(tmp_path: Path) -> None:
    """Both caches keep a frame for good, so half a frame must not get in."""
    whole = png(1)
    good, cut = tmp_path / "good.png", tmp_path / "cut.png"
    _ = good.write_bytes(whole)
    _ = cut.write_bytes(whole[:-20])
    assert fs_products._read_image_blocking(str(good)).status_code == 200
    assert fs_products._read_image_blocking(str(cut)).status_code == 502
