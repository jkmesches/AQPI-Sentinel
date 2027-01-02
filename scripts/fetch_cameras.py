"""Build the map's camera list from Caltrans's and USGS's public camera lists.

Writes `frontend/static/data/cameras-aqpi.json`. Run from anywhere in the repo:

    python scripts/fetch_cameras.py

The cameras are chosen by hand, in `CALTRANS` and `USGS` below. The services give
their positions, and Caltrans's gives the addresses of its pictures. The map loads the pictures
from the owners itself, so nothing here runs on a server. Run it again when a
camera is added, moves, or goes dark.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

CALTRANS_URL = "https://cwwp2.dot.ca.gov/data/d4/cctv/cctvStatusD04.json"
CALTRANS_PICTURES = "https://cwwp2.dot.ca.gov/data/"
USGS_URL = "https://api.waterdata.usgs.gov/nims/v0/cameras"
# The address of each camera's newest picture, 720 px on its longer side.
USGS_PICTURE = "https://usgs-nims-images.s3.amazonaws.com/720/{id}/{id}_newest.jpg"

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "frontend" / "static" / "data" / "cameras-aqpi.json"

REQUEST_TIMEOUT_S = 60
# A river camera can be down for a holiday week. One that is down for longer
# would only ever show an old picture.
MAX_SILENCE = timedelta(days=14)
# The region searched for USGS cameras that the list below doesn't have.
WEST, SOUTH, EAST, NORTH = -123.6, 36.8, -121.2, 38.9


@dataclass(frozen=True)
class Camera:
    """One camera to put on the map.

    Attributes:
        id: The owner's id for it.
        place: The name of the marker. Cameras with one place share a marker.
        view: What sets it apart from the others at its place.
    """

    id: str
    place: str
    view: str = ""


# Places where a high tide or a flooding creek reaches a road.
CALTRANS = (
    Camera("TVE75", "Manzanita, US 101 at SR 1"),
    Camera("TVE74", "Marin City, US 101"),
    Camera("TVE81", "Lucky Drive, US 101"),
    Camera("TVE79", "San Rafael, I-580 at Francisco Boulevard"),
    Camera("TV139", "Highway 37 at Atherton Avenue"),
    Camera("TV136", "Highway 37 at SR 121"),
    Camera("TV950", "Dumbarton Bridge, west approach"),
    Camera("TV437", "US 101 near San Francisquito Creek"),
    Camera("TVB01", "I-880 at Coyote Creek"),
)

USGS = (
    Camera("CA_GUADALUPE_R_ABV_HWY_101_A_SAN_JOSE_CA", "Guadalupe River above US 101"),
    Camera("CA_San_Francisquito_C_A_Stanford_University", "San Francisquito Creek at Stanford"),
    Camera("CA_San_Antonio_C_A_Indian_Creek_Road_nr_Sunol", "San Antonio Creek near Sunol"),
    Camera("CA_Arroyo_De_La_Laguna_at_Highway_84_at_Sunol_CA", "Arroyo de la Laguna at Sunol"),
    Camera(
        "CA_Arroyo_DE_LA_Laguna_A_Corte_Madrid_nr_Pleasanton",
        "Arroyo de la Laguna near Pleasanton",
    ),
    Camera("CA_Altamont_Creek_Upstream_View", "Altamont Creek", "upstream"),
    Camera("CA_Altamont_Creek_Downstream_View", "Altamont Creek", "downstream"),
    Camera("CA_San_Andreas_Lake_A_Dam_nr_Millbrae", "San Andreas Lake at the dam"),
    Camera(
        "CA_San_Francisco_Bay_521_MI_N_of_San_Mateo_Bridge",
        "San Francisco Bay north of the San Mateo Bridge",
    ),
    Camera("CA_Santa_Cruz_Dream_Inn_C1", "Santa Cruz beach", "camera 1"),
    Camera("CA_Santa_Cruz_Dream_Inn_C2", "Santa Cruz beach", "camera 2"),
    Camera("CA_Sunset_State_Beach_C1", "Sunset State Beach", "camera 1"),
    Camera("CA_Sunset_State_Beach_C2", "Sunset State Beach", "camera 2"),
    Camera("CA_Old_River_Near_Byron_CA", "Old River near Byron"),
    Camera("CA_Old_R_A_Bacon_Island", "Old River at Bacon Island"),
    Camera("CA_Middle_River_at_Middle_River", "Middle River"),
    Camera("CA_Connection_Slough_A_Swing_Br_nr_Orwood", "Connection Slough at the swing bridge"),
    Camera(
        "CA_Dutch_Slough_below_Jersey_Island_Road_at_Jersey_Island",
        "Dutch Slough at Jersey Island",
    ),
    Camera("CA_Suisun_Slough_nr_Benicia", "Suisun Slough near Benicia"),
    Camera("CA_Montezuma_Slough_bl_Hunter_Cut_nr_Cordelia", "Montezuma Slough below Hunter Cut"),
    Camera("CA_First_Mallard_Branch_nr_Fairfield", "First Mallard Branch near Fairfield"),
    Camera("CA_Sacramento_R_A_Rio_Vista", "Sacramento River at Rio Vista"),
    Camera("CA_Nemeth_Slough_nr_Courtland", "Nemeth Slough near Courtland"),
    Camera("CA_Green_Slough_nr_Courtland", "Green Slough near Courtland"),
    Camera("CA_Sacramento_River_at_Freeport", "Sacramento River at Freeport", "west fender"),
    Camera(
        "CA_Sacramento_River_at_Freeport_Bridge_East_Fender",
        "Sacramento River at Freeport",
        "east fender",
    ),
)

Json = Mapping[str, Any]


@dataclass(frozen=True)
class Found:
    """A camera as its owner lists it: where it is, and its picture's address."""

    lon: float
    lat: float
    url: str


def read_caltrans(reply: Json) -> dict[str, Found]:
    """Read the cameras in service from Caltrans's list, by the id their names start with.

    Args:
        reply: The list, as Caltrans sends it.

    Returns:
        The cameras. Ones without a position or a picture are left out.
    """
    found = {}
    for entry in reply["data"]:
        camera = entry["cctv"]
        place = camera["location"]
        url = camera["imageData"]["static"]["currentImageURL"]
        name = place["locationName"].split()
        if camera["inService"] != "true" or not name or not url.startswith(CALTRANS_PICTURES):
            continue
        try:
            found[name[0]] = Found(float(place["longitude"]), float(place["latitude"]), url)
        except ValueError:
            continue
    return found


def read_usgs(reply: Sequence[Json], now: datetime) -> dict[str, Found]:
    """Read the cameras that still send pictures from USGS's list, by id.

    Args:
        reply: The list, as USGS sends it.
        now: The current time, with a zone.

    Returns:
        The cameras. Hidden ones and ones silent for over `MAX_SILENCE` are left out.
    """
    found = {}
    for camera in reply:
        newest = camera.get("newestImageDT")
        if camera.get("hideCam") or not newest:
            continue
        if now - datetime.fromisoformat(newest) > MAX_SILENCE:
            continue
        found[camera["camId"]] = Found(
            float(camera["lng"]), float(camera["lat"]), USGS_PICTURE.format(id=camera["camId"])
        )
    return found


def unlisted(found: Mapping[str, Found], listed: Sequence[Camera]) -> list[str]:
    """Name the working cameras in the region that the map's list doesn't have."""
    known = {camera.id for camera in listed}
    return sorted(
        name
        for name, at in found.items()
        if name not in known and WEST <= at.lon <= EAST and SOUTH <= at.lat <= NORTH
    )


def build_features(
    owner: str, wanted: Sequence[Camera], found: Mapping[str, Found]
) -> list[dict[str, Any]]:
    """Make one point for each place, with its cameras' pictures.

    Args:
        owner: Whose cameras they are, as the popup credits them.
        wanted: The cameras to put on the map.
        found: The cameras the owner lists.

    Returns:
        GeoJSON features in the order of `wanted`. A camera its owner doesn't
        list is left out, and a place without any has no feature.
    """
    places: dict[str, dict[str, Any]] = {}
    for camera in wanted:
        at = found.get(camera.id)
        if at is None:
            continue
        feature = places.setdefault(
            camera.place,
            {
                "type": "Feature",
                "properties": {"name": camera.place, "owner": owner, "views": []},
                "geometry": {"type": "Point", "coordinates": [round(at.lon, 5), round(at.lat, 5)]},
            },
        )
        feature["properties"]["views"].append({"id": camera.id, "name": camera.view, "url": at.url})
    return list(places.values())


def fetch_json(url: str) -> Any:  # noqa: ANN401  two services, two shapes
    """Fetch a JSON document.

    Raises:
        requests.RequestException: If the service can't be reached or refuses.
    """
    reply = requests.get(url, timeout=REQUEST_TIMEOUT_S)
    reply.raise_for_status()
    return reply.json()


def build(
    now: datetime, fetch: Callable[[str], Any] = fetch_json
) -> tuple[dict[str, Any], list[str]]:
    """Build the camera list.

    Args:
        now: The current time, with a zone.
        fetch: Gives the JSON at an address.

    Returns:
        The GeoJSON collection, and notes for the person who runs the script.

    Raises:
        ValueError: If an owner lists none of the chosen cameras, so its list must have changed.
    """
    caltrans = read_caltrans(fetch(CALTRANS_URL))
    usgs = read_usgs(fetch(USGS_URL), now)
    features: list[dict[str, Any]] = []
    notes: list[str] = []
    for owner, wanted, found in (("Caltrans", CALTRANS, caltrans), ("USGS", USGS, usgs)):
        made = build_features(owner, wanted, found)
        if not made:
            raise ValueError(f"{owner} lists none of the chosen cameras")
        features += made
        notes += [f"left out, not working: {c.id}" for c in wanted if c.id not in found]
    notes += [f"not on the map: {name}" for name in unlisted(usgs, USGS)]
    return {"type": "FeatureCollection", "features": features}, notes


def main() -> int:
    """Write the camera list.

    Returns:
        0 when the file was written, and 1 when a service failed.
    """
    parser = argparse.ArgumentParser(description="Build the map's camera list.")
    parser.add_argument("--out", type=Path, default=OUT, help="the file to write")
    out: Path = parser.parse_args().out
    try:
        collection, notes = build(datetime.now(tz=UTC))
    except (requests.RequestException, ValueError, KeyError) as error:
        print(f"the camera list was not written: {error!r}", file=sys.stderr)
        return 1
    out.write_text(json.dumps(collection, indent=1) + "\n", encoding="utf-8")
    for note in notes:
        print(note)
    views = sum(len(f["properties"]["views"]) for f in collection["features"])
    print(f"{views} cameras at {len(collection['features'])} places in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
