"""The CO-OPS client: parsing, the cache, retries, timeouts and error replies. Offline.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_coops.py

NOAA is replaced by an httpx mock transport that answers with the real replies cached by
`cosmos-skill`, or with a scripted failure.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import pytest
from cosmos_skill_support import (
    FIXTURES,
    FakeNoaa,
    coops_config,
    make_client,
    no_sleep,
    reply,
)

from backend import config
from backend.cosmos_skill import coops as coops_module
from backend.cosmos_skill.coops import CoopsClient, CoopsError, CoopsReply, parse_reply

DAY = date(2026, 11, 28)
NEXT = date(2026, 11, 29)


def fetch(client: CoopsClient, station: str = "9414290", product: str = "water_level"):  # type: ignore[no-untyped-def]  # a test helper
    return asyncio.run(client.fetch(station, product, DAY, NEXT))


def rows(*pairs: tuple[str, object]) -> bytes:
    return json.dumps({"data": [{"t": t, "v": v} for t, v in pairs]}).encode()


# --- parsing --------------------------------------------------------------------------


def test_a_real_reply_parses_into_minutes_and_meters() -> None:
    body = (FIXTURES / "noaa" / "9414290_water_level_20261122_20261129.json").read_bytes()
    reply = parse_reply(body, 100.0)
    assert reply.station_name == "San Francisco"
    assert reply.error is None
    assert reply.series.minutes.size > 700  # 6-minute data with a few gaps over four days
    assert reply.bad_rows == 0
    assert reply.series.values[0] == 0.525  # the first row of the cached reply


def test_nan_inf_empty_and_garbage_values_are_left_out_not_read_as_numbers() -> None:
    body = rows(
        ("2026-11-28 00:00", "1.0"),
        ("2026-11-28 00:06", "NaN"),
        ("2026-11-28 00:12", "inf"),
        ("2026-11-28 00:18", ""),
        ("2026-11-28 00:24", None),
        ("2026-11-28 00:30", "abc"),
        ("2026-11-28 00:36", "-999"),
        ("2026-11-28 00:42", "9999999"),
        ("not a time", "1.0"),
        ("2026-11-28 00:54", "2.0"),
    )
    reply = parse_reply(body, 100.0)
    assert reply.series.values.tolist() == [1.0, 2.0]
    assert reply.bad_rows == 6  # NaN, inf, "abc", -999 and 9999999 (beyond 100 m), the bad time


def test_a_number_too_large_for_a_float_and_a_boolean_are_left_out() -> None:
    body = rows(
        ("2026-11-28 00:00", 10**400),
        ("2026-11-28 00:06", True),
        ("2026-11-28 00:12", False),
        ("2026-11-28 00:18", 1.5),
    )
    reply = parse_reply(body, 100.0)
    assert reply.series.values.tolist() == [1.5]
    assert reply.bad_rows == 3


def test_a_later_row_for_the_same_minute_wins() -> None:
    reply = parse_reply(rows(("2026-11-28 00:00", "1.0"), ("2026-11-28 00:00", "2.0")), 100.0)
    assert reply.series.values.tolist() == [2.0]


@pytest.mark.parametrize(
    "body",
    [b"", b"<html>502</html>", b'{"data": [', b"[]", b'"x"', b'{"data": 5}', b"\xff\xfe"],
)
def test_a_body_that_is_not_a_coops_reply_raises(body: bytes) -> None:
    with pytest.raises(CoopsError):
        _ = parse_reply(body, 100.0)


def test_deeply_nested_json_raises_instead_of_crashing() -> None:
    with pytest.raises(CoopsError):
        _ = parse_reply(b"[" * 100_000 + b"]" * 100_000, 100.0)


def test_noaa_error_replies_are_classified() -> None:
    datum = parse_reply(
        b'{"error": {"message":" The supported Datum values are: MHHW, MHW"}}', 100.0
    )
    assert datum.datum_missing
    assert datum.cacheable
    none = parse_reply(b'{"error": {"message":"No data was found. Try again."}}', 100.0)
    assert not none.datum_missing
    assert not none.cacheable
    assert none.series.minutes.size == 0


# --- the client -----------------------------------------------------------------------


def body_of(size: int) -> bytes:
    """A valid one-row reply padded to `size` bytes."""
    body = rows(("2026-11-28 00:00", "1.0"))
    return body + b" " * (size - len(body))


@pytest.mark.parametrize(("extra", "accepted"), [(0, True), (1, False)])
def test_a_reply_over_the_size_limit_is_refused_without_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: int, accepted: bool
) -> None:
    monkeypatch.setattr(coops_module, "MAX_REPLY_BYTES", 1000)
    noaa = FakeNoaa(script=[(200, body_of(1000 + extra))])
    if accepted:
        assert fetch(make_client(noaa, tmp_path)).series.values.tolist() == [1.0]
    else:
        with pytest.raises(CoopsError, match="sent more than 1000 bytes"):
            _ = fetch(make_client(noaa, tmp_path))
        assert not list(tmp_path.glob("*"))
    assert len(noaa.requests) == 1


def test_a_very_long_reply_is_cut_off_at_the_size_limit(tmp_path: Path) -> None:
    sent: list[int] = []

    async def long() -> AsyncIterator[bytes]:
        for _ in range(100):
            sent.append(1)
            yield b"x" * 1024 * 1024

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=long()))
    )
    client = CoopsClient(http, tmp_path, coops_config(), no_sleep)
    with pytest.raises(CoopsError, match="sent more than"):
        _ = fetch(client)
    assert len(sent) == 6  # 5 MB and the chunk that passed it


def test_a_compressed_reply_is_refused_and_not_expanded(tmp_path: Path) -> None:
    asked: list[str] = []
    squeezed = gzip.compress(body_of(200))  # a valid reply, had it been expanded

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers["accept-encoding"])
        return reply(200, squeezed, "gzip")

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    client = CoopsClient(http, tmp_path, coops_config(), no_sleep)
    with pytest.raises(CoopsError, match="compressed reply"):
        _ = fetch(client)
    assert asked == ["identity"]


def test_a_single_day_and_a_single_attempt_are_allowed(tmp_path: Path) -> None:
    client = make_client(FakeNoaa(), tmp_path, attempts=1)
    got = asyncio.run(client.fetch("9414290", "water_level", DAY, DAY))
    assert got.series.minutes.size > 0


def test_a_forgotten_range_is_asked_for_again_and_others_stay(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    client = make_client(noaa, tmp_path)
    for station in ("9414290", "9414523"):
        for product in ("water_level", "predictions"):
            _ = fetch(client, station, product)
    asyncio.run(client.forget("9414290", DAY, NEXT))
    asyncio.run(client.forget("9414290", DAY, NEXT))  # nothing left to delete
    assert {p.name[:7] for p in tmp_path.iterdir()} == {"9414523"}
    _ = fetch(client)
    assert len(noaa.requests) == 5


def test_a_cache_entry_that_cannot_be_deleted_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "9414290_water_level_20261128_20261129.json").mkdir()
    asyncio.run(make_client(FakeNoaa(), tmp_path).forget("9414290", DAY, NEXT))
    assert "cannot delete" in caplog.text


def test_an_oversized_cache_file_is_ignored_and_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(coops_module, "MAX_REPLY_BYTES", 1000)
    noaa = FakeNoaa(script=[(200, body_of(200)), (200, body_of(300))])
    _ = fetch(make_client(noaa, tmp_path))
    (cache,) = tmp_path.glob("*.json")
    _ = cache.write_bytes(body_of(1001))
    assert fetch(make_client(noaa, tmp_path)).series.values.tolist() == [1.0]
    assert len(noaa.requests) == 2
    assert cache.stat().st_size == 300


def test_replies_are_parsed_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[threading.Thread] = []

    def watched(body: bytes, max_abs_m: float) -> CoopsReply:
        threads.append(threading.current_thread())
        return parse_reply(body, max_abs_m)

    monkeypatch.setattr(coops_module, "parse_reply", watched)
    noaa = FakeNoaa(script=[(200, body_of(200))])
    _ = fetch(make_client(noaa, tmp_path))
    _ = fetch(make_client(noaa, tmp_path))  # from the cache
    assert len(threads) == 2
    assert threading.main_thread() not in threads


def waiting_client(noaa: FakeNoaa, cache: Path, slept: list[float]) -> CoopsClient:
    """A client with the shipped waits, which it notes in `slept` in place of waiting."""

    async def note(seconds: float) -> None:
        slept.append(seconds)

    settings = replace(
        coops_config(attempts=config.COOPS_ATTEMPTS),
        backoff_s=config.COOPS_BACKOFF_S,
        pace_s=config.COOPS_PACE_S,
    )
    return CoopsClient(noaa.client(), cache, settings, note)


def test_a_request_is_followed_by_the_pace_pause_and_a_cached_reply_is_not(
    tmp_path: Path,
) -> None:
    slept: list[float] = []
    client = waiting_client(FakeNoaa(), tmp_path / "new" / "folder", slept)
    _ = fetch(client)
    _ = fetch(client)
    assert slept == [0.5]


def test_retries_wait_two_then_four_seconds_and_not_after_the_last(tmp_path: Path) -> None:
    slept: list[float] = []
    with pytest.raises(CoopsError):
        _ = fetch(waiting_client(FakeNoaa(script=[503] * 3), tmp_path, slept))
    assert slept == [2.0, 4.0]


def test_a_second_fetch_of_the_same_day_sends_no_request(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    client = make_client(noaa, tmp_path)
    first = fetch(client)
    sent = len(noaa.requests)
    again = fetch(make_client(noaa, tmp_path))  # a new client, as after a restart
    assert sent == 1
    assert len(noaa.requests) == 1
    assert again.series.values.tolist() == first.series.values.tolist()


def test_the_request_asks_for_navd88_gmt_meters_at_six_minutes(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    _ = fetch(make_client(noaa, tmp_path), product="predictions")
    sent = noaa.requests[0]
    assert sent["datum"] == "NAVD"
    assert sent["time_zone"] == "gmt"
    assert sent["units"] == "metric"
    assert sent["interval"] == "6"
    assert (sent["begin_date"], sent["end_date"]) == ("20261128", "20261129")


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_transient_status_is_retried_then_succeeds(tmp_path: Path, status: int) -> None:
    noaa = FakeNoaa(script=[status, status])
    reply = fetch(make_client(noaa, tmp_path))
    assert len(noaa.requests) == 3
    assert reply.series.minutes.size > 0


def test_retries_are_bounded_and_nothing_is_cached_or_invented(tmp_path: Path) -> None:
    noaa = FakeNoaa(script=[503] * 10)
    with pytest.raises(CoopsError, match="after 3 attempts"):
        _ = fetch(make_client(noaa, tmp_path))
    assert len(noaa.requests) == 3
    assert not list(tmp_path.glob("*"))


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectTimeout("no route"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("cut"),
    ],
)
def test_transport_errors_are_retried_and_then_raised(tmp_path: Path, failure: Exception) -> None:
    noaa = FakeNoaa(script=[failure, failure, failure])
    with pytest.raises(CoopsError, match="3 attempts"):
        _ = fetch(make_client(noaa, tmp_path))
    ok = FakeNoaa(script=[failure])
    assert fetch(make_client(ok, tmp_path)).series.minutes.size > 0


def test_a_server_that_never_answers_hits_the_request_timeout(tmp_path: Path) -> None:
    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, content=b"{}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(hang))
    client = CoopsClient(http, tmp_path, coops_config(attempts=2, request_timeout_s=0.05), no_sleep)
    with pytest.raises(CoopsError, match="TimeoutError"):
        _ = asyncio.run(client.fetch("9414290", "water_level", DAY, NEXT))


def test_a_damaged_reply_is_retried_and_never_cached(tmp_path: Path) -> None:
    noaa = FakeNoaa(script=[(200, b'{"data": [{"t": "2026-11-28 00:00"'), (200, b"<html>")])
    reply = fetch(make_client(noaa, tmp_path))
    assert len(noaa.requests) == 3
    assert reply.series.minutes.size > 0


def test_a_missing_datum_reply_is_cached_and_a_no_data_reply_is_not(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    datum = fetch(make_client(noaa, tmp_path), station="9414458")
    assert datum.datum_missing
    _ = fetch(make_client(noaa, tmp_path), station="9414458")
    assert len(noaa.requests) == 1
    gone = fetch(make_client(noaa, tmp_path), station="9414688")
    assert gone.error is not None
    assert not gone.datum_missing
    _ = fetch(make_client(noaa, tmp_path), station="9414688")
    assert len(noaa.requests) == 3  # asked again, since NOAA's gap may fill


def test_a_corrupt_cache_file_is_ignored_and_replaced(tmp_path: Path) -> None:
    noaa = FakeNoaa()
    _ = fetch(make_client(noaa, tmp_path))
    (cache,) = tmp_path.glob("*.json")
    _ = cache.write_bytes(b'{"data": [')
    reply = fetch(make_client(noaa, tmp_path))
    assert len(noaa.requests) == 2
    assert reply.series.minutes.size > 0
    assert json.loads(cache.read_text())["data"]


def test_a_hard_http_error_is_not_retried(tmp_path: Path) -> None:
    noaa = FakeNoaa(script=[404])
    with pytest.raises(CoopsError, match="404"):
        _ = fetch(make_client(noaa, tmp_path))
    assert len(noaa.requests) == 1


@pytest.mark.parametrize(
    ("station", "product"),
    [
        ("../x", "water_level"),
        ("9414290/", "water_level"),
        ("", "water_level"),
        ("9414290", "currents"),
        ("9414290", ""),
    ],
)
def test_a_bad_station_or_product_is_refused_before_any_request(
    tmp_path: Path, station: str, product: str
) -> None:
    noaa = FakeNoaa()
    with pytest.raises(ValueError, match="bad CO-OPS request"):
        _ = asyncio.run(make_client(noaa, tmp_path).fetch(station, product, DAY, NEXT))
    assert noaa.requests == []


def test_a_reversed_date_range_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="bad CO-OPS request"):
        _ = asyncio.run(
            make_client(FakeNoaa(), tmp_path).fetch("9414290", "water_level", NEXT, DAY)
        )


def test_the_client_refuses_nonsense_settings(tmp_path: Path) -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(FakeNoaa().handler))
    with pytest.raises(ValueError, match="attempts"):
        _ = CoopsClient(http, tmp_path, coops_config(attempts=0))
    with pytest.raises(ValueError, match="timeout"):
        _ = CoopsClient(http, tmp_path, coops_config(request_timeout_s=0.0))


def test_an_unwritable_cache_folder_does_not_hide_a_good_reply(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    _ = blocker.write_text("a file where the cache folder should be")
    noaa = FakeNoaa()
    reply = fetch(make_client(noaa, blocker / "cache"))
    assert reply.series.minutes.size > 0
    _ = fetch(make_client(noaa, blocker / "cache"))
    assert len(noaa.requests) == 2  # nothing could be cached, so the rerun asks again
