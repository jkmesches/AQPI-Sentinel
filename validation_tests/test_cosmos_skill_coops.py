"""The CO-OPS client: parsing, the cache, retries, timeouts and error replies. Offline.

Run with pytest from the project root:

    python -m pytest validation_tests/test_cosmos_skill_coops.py

NOAA is replaced by an httpx mock transport that answers with the real replies cached by
`cosmos-skill`, or with a scripted failure.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from cosmos_skill_support import FIXTURES, FakeNoaa, coops_config, make_client, no_sleep

from backend.cosmos_skill.coops import CoopsClient, CoopsError, parse_reply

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
