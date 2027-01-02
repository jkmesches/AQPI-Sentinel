"""Tests for scripts/fetch_cameras.py, with made-up answers from the owners. No network."""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_cameras as fetch  # noqa: E402  needs the scripts folder on the path

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)
PICTURE = "https://cwwp2.dot.ca.gov/data/d4/cctv/image/a/a.jpg"


def caltrans(name: str = "TV950 -- SR-84 : AT SUBSTATION", **over: str) -> dict[str, Any]:
    """Build one camera as Caltrans sends it."""
    given = {"longitude": "-122.1371", "latitude": "37.4918", "url": PICTURE, "on": "true", **over}
    return {
        "cctv": {
            "location": {
                "locationName": name,
                "longitude": given["longitude"],
                "latitude": given["latitude"],
            },
            "inService": given["on"],
            "imageData": {"static": {"currentImageURL": given["url"]}},
        }
    }


def usgs(name: str, hours_ago: float = 1, **over: object) -> dict[str, Any]:
    """Build one camera as USGS sends it."""
    newest = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    camera = {"camId": name, "lat": "37.5", "lng": "-122.5", "newestImageDT": newest}
    return {**camera, **over}


def test_a_caltrans_camera_has_its_place_and_picture() -> None:
    found = fetch.read_caltrans({"data": [caltrans()]})
    assert found == {"TV950": fetch.Found(-122.1371, 37.4918, PICTURE)}


@pytest.mark.parametrize(
    "over",
    [
        {"on": "false"},
        {"url": ""},
        {"url": "http://elsewhere.test/a.jpg"},
        {"latitude": "Not Reported"},
        {"name": ""},
    ],
)
def test_a_caltrans_camera_that_cannot_be_shown_is_left_out(over: dict[str, str]) -> None:
    assert fetch.read_caltrans({"data": [caltrans(**over)]}) == {}


@pytest.mark.parametrize(("days", "kept"), [(0, True), (14, True), (14.01, False), (700, False)])
def test_a_usgs_camera_must_have_sent_a_picture(days: float, kept: bool) -> None:  # noqa: FBT001  a parametrized case
    assert ("a" in fetch.read_usgs([usgs("a", 24 * days)], NOW)) == kept


def test_hidden_and_silent_usgs_cameras_are_left_out() -> None:
    cameras = [usgs("a", hideCam=True), usgs("b", newestImageDT=None), usgs("c", hideCam=False)]
    found = fetch.read_usgs(cameras, NOW)
    assert list(found) == ["c"]
    assert found["c"].url.endswith("/720/c/c_newest.jpg")


def test_cameras_at_one_place_share_a_marker() -> None:
    wanted = (
        fetch.Camera("up", "Creek", "upstream"),
        fetch.Camera("gone", "Lake"),
        fetch.Camera("down", "Creek", "downstream"),
    )
    found = {
        "up": fetch.Found(-122.123456, 37.654321, "https://x.test/1"),
        "down": fetch.Found(-122.2, 37.7, "https://x.test/2"),
    }
    [creek] = fetch.build_features("USGS", wanted, found)
    assert creek["geometry"]["coordinates"] == [-122.12346, 37.65432]
    assert creek["properties"] == {
        "name": "Creek",
        "owner": "USGS",
        "views": [
            {"id": "up", "name": "upstream", "url": "https://x.test/1"},
            {"id": "down", "name": "downstream", "url": "https://x.test/2"},
        ],
    }


def answers(*river: dict[str, Any]) -> dict[str, Any]:
    """Build both services' answers, with one chosen camera at each."""
    return {
        fetch.CALTRANS_URL: {"data": [caltrans()]},
        fetch.USGS_URL: [usgs(fetch.USGS[0].id), *river],
    }


def test_the_notes_name_what_is_missing_and_what_is_new() -> None:
    reply = answers(usgs("CA_New_Creek"), usgs("CA_Far_Creek", lat="33.0"))
    collection, notes = fetch.build(NOW, reply.__getitem__)
    owners = [f["properties"]["owner"] for f in collection["features"]]
    assert owners == ["Caltrans", "USGS"]
    assert "left out, not working: TVE75" in notes
    assert [n for n in notes if n.startswith("not on the map")] == ["not on the map: CA_New_Creek"]


@pytest.mark.parametrize("empty", [fetch.CALTRANS_URL, fetch.USGS_URL])
def test_an_owner_without_any_chosen_camera_stops_it(empty: str) -> None:
    reply = answers()
    reply[empty] = {"data": []} if empty == fetch.CALTRANS_URL else []
    with pytest.raises(ValueError, match="none of the chosen cameras"):
        fetch.build(NOW, reply.__getitem__)


def test_a_failed_service_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise requests.ConnectionError("no route")

    out = tmp_path / "cameras.json"
    out.write_text("old")
    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(sys, "argv", ["fetch_cameras.py", "--out", str(out)])
    assert fetch.main() == 1
    assert out.read_text() == "old"
    assert "was not written" in capsys.readouterr().err


def test_no_camera_is_chosen_twice() -> None:
    chosen = [camera.id for camera in (*fetch.CALTRANS, *fetch.USGS)]
    assert len(set(chosen)) == len(chosen)


@pytest.mark.parametrize("profile", ["config.py", "profiles/xqpi.py"])
def test_a_profile_offers_cameras_only_with_a_file(profile: str) -> None:
    source = (ROOT / "backend" / profile).read_text(encoding="utf-8")
    listed = re.search(r"^MAP_OVERLAYS:[^=]*=\s*\(([^)]*)\)", source, re.MULTILINE)
    assert listed is not None
    name = "xqpi" if "xqpi" in profile else "aqpi"
    path = ROOT / "frontend" / "static" / "data" / f"cameras-{name}.json"
    assert ('"cameras"' in listed.group(1)) == path.is_file()
    if path.is_file():
        assert json.loads(path.read_text(encoding="utf-8"))["features"]
