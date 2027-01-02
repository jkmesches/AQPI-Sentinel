"""Build the map's camera list from Caltrans's and USGS's public camera lists.

Writes `frontend/static/data/cameras-aqpi.json` for the map, and
`backend/reference/saved_cameras.json`, the cameras whose pictures the server can
save. Run from anywhere in the repo:

    python scripts/fetch_cameras.py

The cameras are chosen by hand, in `CALTRANS` and `USGS` below. The services give
their positions, and Caltrans's gives the addresses of its pictures. The map loads the pictures
from the owners itself. Run it again when a
camera is added, moves, or goes dark.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

CALTRANS_URL = "https://cwwp2.dot.ca.gov/data/d4/cctv/cctvStatusD04.json"
CALTRANS_PICTURES = "https://cwwp2.dot.ca.gov/data/"
CALTRANS_VIDEOS = "https://wzmedia.dot.ca.gov/"
USGS_URL = "https://api.waterdata.usgs.gov/nims/v0/cameras"
# The address of each camera's newest picture, 720 px on its longer side.
USGS_PICTURE = "https://usgs-nims-images.s3.amazonaws.com/720/{id}/{id}_newest.jpg"
# The same picture at about 11 KB. The map reads its age.
USGS_THUMB = "https://usgs-nims-images.s3.amazonaws.com/thumbnail/{id}/{id}_newest.jpg"

REPO = Path(__file__).resolve().parent.parent
OUT = REPO / "frontend" / "static" / "data" / "cameras-aqpi.json"
SAVED_OUT = REPO / "backend" / "reference" / "saved_cameras.json"

REQUEST_TIMEOUT_S = 60
# A river camera can be down for a holiday week. One that is down for longer
# would only ever show an old picture.
MAX_SILENCE = timedelta(days=14)
# The region of the map's cameras. One listed elsewhere has a wrong position.
WEST, SOUTH, EAST, NORTH = -123.6, 36.8, -121.2, 38.9


@dataclass(frozen=True)
class Camera:
    """One camera to put on the map.

    Attributes:
        id: The owner's id for it.
        place: The name of the marker. Cameras with one place share a marker.
        view: What sets it apart from the others at its place.
        video: Whether its live video has been seen to play in a browser. Caltrans
            lists some that are gone, damaged, or say "No video".
    """

    id: str
    place: str
    view: str = ""
    video: bool = False


# Places where a high tide or a flooding creek reaches a road.
CALTRANS = (
    Camera("TVE75", "Manzanita, US 101 at SR 1"),
    Camera("TVE74", "Marin City, US 101"),
    Camera("TVE81", "Lucky Drive, US 101"),
    Camera("TVE79", "San Rafael, I-580 at Francisco Boulevard"),
    Camera("TV139", "Highway 37 at Atherton Avenue"),
    Camera("TV136", "Highway 37 at SR 121", video=True),
    Camera("TV950", "Dumbarton Bridge, west approach"),
    Camera("TV437", "US 101 near San Francisquito Creek"),
    Camera("TVB01", "I-880 at Coyote Creek"),
    Camera("TV429", "US 101 at Woodside Road", video=True),
    Camera("TVE01", "SR 92 at Foster City Boulevard", video=True),
    Camera("TVC98", "SR 237 at North First Street", video=True),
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

# The towns, roads, and waters that the search box also finds each place by. It
# shows the first one beside the place.
NEAR = {
    "Manzanita, US 101 at SR 1": "Mill Valley, Sausalito, Tam Junction, Richardson Bay",
    "Marin City, US 101": "Sausalito, Mill Valley",
    "Lucky Drive, US 101": "Corte Madera, Larkspur, Greenbrae",
    "San Rafael, I-580 at Francisco Boulevard": "San Rafael, Canal district",
    "Highway 37 at Atherton Avenue": "Novato, Black Point, Petaluma River",
    "Highway 37 at SR 121": "Sonoma, Sears Point, Tolay Creek",
    "Dumbarton Bridge, west approach": "Menlo Park, East Palo Alto, SR 84",
    "US 101 near San Francisquito Creek": "Palo Alto, East Palo Alto, Embarcadero Road",
    "I-880 at Coyote Creek": "Fremont, Milpitas, SR 262",
    "US 101 at Woodside Road": "Redwood City, SR 84, Redwood Creek",
    "SR 92 at Foster City Boulevard": "Foster City, San Mateo, San Mateo Bridge",
    "SR 237 at North First Street": "Alviso, San Jose, Milpitas",
    "Guadalupe River above US 101": "San Jose, Santa Clara",
    "San Francisquito Creek at Stanford": "Stanford, Palo Alto, Menlo Park",
    "San Antonio Creek near Sunol": "Sunol, Indian Creek Road",
    "Arroyo de la Laguna at Sunol": "Sunol, SR 84",
    "Arroyo de la Laguna near Pleasanton": "Pleasanton",
    "Altamont Creek": "Livermore",
    "San Andreas Lake at the dam": "Millbrae, San Bruno",
    "San Francisco Bay north of the San Mateo Bridge": "San Leandro, San Mateo, Hayward",
    "Santa Cruz beach": "Santa Cruz, Dream Inn, Cowell Beach, Monterey Bay",
    "Sunset State Beach": "Watsonville, Monterey Bay",
    "Old River near Byron": "Byron, Discovery Bay, Delta",
    "Old River at Bacon Island": "Bacon Island, Delta",
    "Middle River": "Middle River, Delta",
    "Connection Slough at the swing bridge": "Orwood, Mandeville Island, Delta",
    "Dutch Slough at Jersey Island": "Oakley, Bethel Island, Delta",
    "Suisun Slough near Benicia": "Benicia, Suisun Marsh",
    "Montezuma Slough below Hunter Cut": "Cordelia, Suisun Marsh",
    "First Mallard Branch near Fairfield": "Fairfield, Suisun Marsh",
    "Sacramento River at Rio Vista": "Rio Vista, Delta",
    "Nemeth Slough near Courtland": "Courtland, Delta",
    "Green Slough near Courtland": "Courtland, Delta",
    "Sacramento River at Freeport": "Freeport, Sacramento, Delta",
}

Json = Mapping[str, Any]


@dataclass(frozen=True)
class Found:
    """A camera as its owner lists it: where it is, and the addresses of what it sends."""

    lon: float
    lat: float
    url: str
    video: str = ""
    thumb: str = ""


# What reading an entry of another shape than the services send now can raise.
WRONG_SHAPE = (KeyError, IndexError, TypeError, AttributeError, ValueError)


def position(lon: str, lat: str) -> tuple[float, float]:
    """Read a position.

    Raises:
        ValueError: If it isn't a number, or isn't in the region.
    """
    x, y = float(lon), float(lat)
    # A NaN fails this too.
    if not (WEST <= x <= EAST and SOUTH <= y <= NORTH):
        raise ValueError(f"{lon}, {lat} isn't in the region")
    return x, y


def read_caltrans(reply: Json) -> dict[str, Found]:
    """Read the cameras in service from Caltrans's list, by the id their names start with.

    Args:
        reply: The list, as Caltrans sends it.

    Returns:
        The cameras. Ones without a picture or a position in the region are left out.

    Raises:
        ValueError: If it isn't a list of cameras.
    """
    if not isinstance(reply, dict) or not isinstance(reply.get("data"), list):
        raise ValueError("Caltrans sent no list of cameras")  # noqa: TRY004  data, not a caller's type
    found = {}
    for entry in reply["data"]:
        try:
            camera = entry["cctv"]
            place, pictures = camera["location"], camera["imageData"]
            url = pictures["static"]["currentImageURL"]
            name = place["locationName"].split()[0]
            if camera["inService"] != "true" or not url.startswith(CALTRANS_PICTURES):
                continue
            video = str(pictures.get("streamingVideoURL"))
            if not video.startswith(CALTRANS_VIDEOS):
                video = ""
            found[name] = Found(*position(place["longitude"], place["latitude"]), url, video)
        except WRONG_SHAPE:
            continue
    return found


def read_usgs(reply: Sequence[Json], now: datetime) -> dict[str, Found]:
    """Read the cameras that still send pictures from USGS's list, by id.

    Args:
        reply: The list, as USGS sends it.
        now: The current time, with a zone.

    Returns:
        The cameras. Hidden ones, ones silent for over `MAX_SILENCE`, and ones
        outside the region are left out.

    Raises:
        ValueError: If it isn't a list of cameras.
    """
    if not isinstance(reply, list):
        raise ValueError("USGS sent no list of cameras")  # noqa: TRY004  data, not a caller's type
    found = {}
    for camera in reply:
        try:
            if camera.get("hideCam"):
                continue
            if now - datetime.fromisoformat(camera["newestImageDT"]) > MAX_SILENCE:
                continue
            name = camera["camId"]
            if not re.fullmatch(r"\w+", name, re.ASCII):
                continue
            found[name] = Found(
                *position(camera["lng"], camera["lat"]),
                USGS_PICTURE.format(id=name),
                thumb=USGS_THUMB.format(id=name),
            )
        except WRONG_SHAPE:
            continue
    return found


def unlisted(found: Mapping[str, Found], listed: Sequence[Camera]) -> list[str]:
    """Name the working cameras that the map's list doesn't have."""
    return sorted(set(found) - {camera.id for camera in listed})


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
        near = NEAR.get(camera.place, "")
        feature = places.setdefault(
            camera.place,
            {
                "type": "Feature",
                "properties": {"name": camera.place, "near": near, "owner": owner, "views": []},
                "geometry": {"type": "Point", "coordinates": [round(at.lon, 5), round(at.lat, 5)]},
            },
        )
        view = {"id": camera.id, "name": camera.view, "url": at.url}
        if at.thumb:
            view["thumb"] = at.thumb
        if camera.video and at.video:
            view["video"] = at.video
        feature["properties"]["views"].append(view)
    return list(places.values())


def saved_pictures(collection: Json) -> dict[str, str]:
    """List the pictures the server saves, which are Caltrans's. USGS keeps its own.

    Args:
        collection: The camera list.

    Returns:
        The pictures' addresses by camera id.
    """
    return {
        view["id"]: view["url"]
        for feature in collection["features"]
        if feature["properties"]["owner"] == "Caltrans"
        for view in feature["properties"]["views"]
    }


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


def write_json(path: Path, value: object) -> None:
    """Write a JSON file in one step, so that a failed write keeps the old one.

    Raises:
        OSError: If the folder can't be written.
        ValueError: If a number in it isn't finite.
    """
    text = json.dumps(value, indent=1, allow_nan=False) + "\n"
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    part.replace(path)


def main() -> int:
    """Write the camera list.

    Returns:
        0 when the file was written, and 1 when a service failed.
    """
    parser = argparse.ArgumentParser(description="Build the map's camera list.")
    parser.add_argument("--out", type=Path, default=OUT, help="the map's list")
    parser.add_argument("--saved-out", type=Path, default=SAVED_OUT, help="the server's list")
    args = parser.parse_args()
    out: Path = args.out
    saved_out: Path = args.saved_out
    try:
        collection, notes = build(datetime.now(tz=UTC))
    except (requests.RequestException, ValueError, KeyError) as error:
        print(f"the camera list was not written: {error!r}", file=sys.stderr)
        return 1
    write_json(out, collection)
    write_json(saved_out, saved_pictures(collection))
    for note in notes:
        print(note)
    views = sum(len(f["properties"]["views"]) for f in collection["features"])
    print(f"{views} cameras at {len(collection['features'])} places in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
