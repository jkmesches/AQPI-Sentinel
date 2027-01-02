"""List the named lakes, ponds, reservoirs, lagoons, and bays of a region.

`fetch_hydrology.py` runs this for the map's search box. It needs two USGS
downloads, since neither is enough alone. The Geographic Names Information
System (GNIS) has the official names with a point for each, and it knows the
bays. The high-resolution National Hydrography Dataset (NHD) has the outlines,
and its copy of the names is a few years old and has gaps, such as Lexington
Reservoir.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

from usgs_files import Bounds, Outline, Point, RangeFile, read_outlines, read_table

DOWNLOADS = "https://prd-tnm.s3.amazonaws.com/StagedProducts"
NAMES_URL = DOWNLOADS + "/GeographicNames/DomesticNames/DomesticNames_{state}_Text.zip"
OUTLINES_URL = DOWNLOADS + "/Hydrography/NHD/HU4/Shape/NHD_H_{code}_HU4_Shape.zip"

WORKERS = 4
PIECE_BYTES = 4 << 20  # the size of each request

# What each class of the names list is called on the map. A swamp counts only if
# its name says it is a lake or a pond, as Turtle Lake and Nearys Lagoon do.
CLASS_KINDS = {"Lake": "lake", "Reservoir": "reservoir", "Bay": "bay", "Swamp": ""}
# The list also has stretches of rivers, a few meadows, and a school among the
# lakes, and dams and tanks among the reservoirs. An empty string leaves them out.
WORD_KINDS = {
    "lake": "lake",
    "pond": "pond",
    "reservoir": "reservoir",
    "forebay": "reservoir",
    "forbay": "reservoir",  # as the list spells Tiger Creek Forebay
    "afterbay": "reservoir",
    "lagoon": "lagoon",
    "bay": "bay",
    "cove": "bay",
    "arm": "bay",
    "inlet": "bay",
    "river": "",
    "creek": "",
    "slough": "",
    "meadow": "",
    "flat": "",
    "dam": "",
    "tank": "",
    "academy": "",
}
GONE = "(historical)"
# San Francisco renamed Stow Lake in January 2024, and the list hasn't followed.
NEW_NAMES = {235569: "Blue Heron Lake"}

# The NHD's codes for a lake or pond, a reservoir, and a dry lake. An unnamed
# marsh around a point is not the lake the point is for.
OPEN_WATER = frozenset({"390", "436", "361"})
# About 2 km. The names list has some lakes twice, up to 0.017 degrees apart.
TWIN_DEG = 0.02
# About 5 km. The NHD gives a few polygons the number of a lake elsewhere with the
# same name. The others are within 2 km of the official point.
STRAY_DEG = 0.05

ACRES_PER_KM2 = 247.105


@dataclass(frozen=True)
class Name:
    """A name on the official list."""

    text: str
    kind: str
    """Such as "pond", or an empty string for what is not a body of water."""
    at: Point | None
    """Where the list puts it, if it does."""
    formerly: str = ""
    """An old name that people still use, or an empty string."""


@dataclass(frozen=True)
class Water:
    """One polygon of water."""

    name_id: int
    """The name's number on the official list, or 0 without a name."""
    name: str
    code: str
    """What sort of water it is, as the NHD numbers them."""
    area_km2: float
    outline: Outline


@dataclass(frozen=True)
class Watershed:
    """A HUC-8 watershed."""

    name: str
    outline: Outline


@dataclass(frozen=True)
class Lake:
    """A named body of water, of one polygon or more."""

    name: Name
    at: Point
    """A point on the water, or the official one if there is no outline."""
    bounds: Bounds | None
    area_km2: float
    """Zero without an outline."""


def kind_of(name: str, feature_class: str) -> str:
    """Decide what to call a body of water.

    The last word that says so decides, so Bay Street Reservoir is a reservoir
    and Lake Hill Cove is a bay. Without one, the list's class does.

    Args:
        name: The name.
        feature_class: Its class on the names list.

    Returns:
        The kind, or an empty string for what is not a body of water or is gone.
    """
    if feature_class not in CLASS_KINDS or GONE in name:
        return ""
    for word in reversed(re.findall(r"[a-z]+", name.lower())):
        kind = WORD_KINDS.get(word, WORD_KINDS.get(word.removesuffix("s")))
        if kind is not None:
            return kind
    return CLASS_KINDS[feature_class]


def read_names(text: str) -> dict[int, Name]:
    """Read a state's file of official names.

    Args:
        text: The file, with a header and fields between vertical bars.

    Returns:
        The names by number. Hills and towns are in it with an empty kind, so
        that a polygon with such a number is not taken for an unlisted lake.

    Raises:
        KeyError: If a column is missing.
        ValueError: If a number is malformed.
    """
    names: dict[int, Name] = {}
    for row in csv.DictReader(io.StringIO(text), delimiter="|", quoting=csv.QUOTE_NONE):
        number, text_now = int(row["feature_id"]), row["feature_name"].strip()
        # An unknown position is blank or zero.
        x, y = float(row["prim_long_dec"] or 0), float(row["prim_lat_dec"] or 0)
        at = (x, y) if x and y else None
        name = Name(text_now, kind_of(text_now, row["feature_class"]), at)
        if number in NEW_NAMES and text_now != NEW_NAMES[number]:
            name = replace(name, text=NEW_NAMES[number], formerly=text_now)
        names[number] = name
    return names


def read_water(
    rows: Sequence[Mapping[str, str]], outlines: Sequence[Outline | None]
) -> dict[str, Water]:
    """Pair the NHD's table of water bodies with their outlines.

    Args:
        rows: The table.
        outlines: The outlines in the same order.

    Returns:
        The polygons by their permanent identifier, since a polygon on a divide
        is in the downloads of both watersheds.

    Raises:
        KeyError: If a column is missing.
        ValueError: If the two don't have the same length.
    """
    return {
        row["permanent_"]: Water(
            name_id=int(row["gnis_id"] or 0),
            name=row["gnis_name"],
            code=row["ftype"],
            area_km2=float(row["areasqkm"]),
            outline=outline,
        )
        for row, outline in zip(rows, outlines, strict=True)
        if outline is not None
    }


def gap(a: Bounds, b: Bounds) -> float:
    """Measure how far apart two boxes are.

    Args:
        a: West, south, east, and north.
        b: The same of the other box. A point is a box without a size.

    Returns:
        The distance in degrees along the axis they are farther apart on, which
        is zero or less for boxes that touch or overlap.
    """
    return max(b[0] - a[2], a[0] - b[2], b[1] - a[3], a[1] - b[3])


def merge(name: Name, water: Sequence[Water]) -> Lake:
    """Merge the polygons of one lake.

    Args:
        name: The lake's name.
        water: Its polygons, at least one. One that is far from the largest
            belongs to something else and is left out.

    Returns:
        The lake, with a point on its largest part.
    """
    largest = max(water, key=lambda w: w.area_km2)
    parts = [w for w in water if gap(w.outline.bounds, largest.outline.bounds) <= STRAY_DEG]
    wests, souths, easts, norths = zip(*(w.outline.bounds for w in parts), strict=True)
    bounds = (min(wests), min(souths), max(easts), max(norths))
    return Lake(name, largest.outline.middle(), bounds, sum(w.area_km2 for w in parts))


def match(names: Mapping[int, Name], water: Iterable[Water]) -> list[Lake]:
    """Match the names with the outlines.

    Args:
        names: The official names by number.
        water: The polygons.

    Returns:
        The lakes with a polygon of that name, and then the others.
    """
    named: dict[int, list[Water]] = defaultdict(list)
    unnamed: list[Water] = []
    for polygon in water:
        if polygon.name_id:
            named[polygon.name_id].append(polygon)
        elif polygon.code in OPEN_WATER:
            unnamed.append(polygon)
    matched: dict[int, Lake] = {}
    for number, polygons in named.items():
        text = polygons[0].name
        # Without the official class, only the name can say that it is a lake.
        name = names.get(number, Name(text, kind_of(text, "Swamp"), None))
        if not name.kind:
            continue
        lake = merge(name, polygons)
        if name.at is None or gap((*name.at, *name.at), box_of(lake)) <= STRAY_DEG:
            matched[number] = lake
    rest = [name for number, name in names.items() if name.kind and number not in matched]
    return place(rest, unnamed, list(matched.values()))


def place(names: Sequence[Name], unnamed: Sequence[Water], known: Sequence[Lake]) -> list[Lake]:
    """Add the names that no polygon has to the lakes.

    Args:
        names: The names.
        unnamed: The polygons without a name.
        known: The lakes that have been matched.

    Returns:
        The known lakes, and then a lake for each name that the list gives a
        position. It has the outline of the unnamed polygon around that point, if
        there is one. Otherwise it is only a point, and a second entry of a lake
        is left out.
    """
    points = [(name, name.at) for name in names if name.at is not None]
    around = {at: w for w in unnamed for _, at in points if w.outline.contains(at)}
    lakes = [*known, *(merge(name, [around[at]]) for name, at in points if at in around)]
    same_name: dict[str, list[Lake]] = defaultdict(list)
    for lake in lakes:
        same_name[lake.name.text].append(lake)
    for name, at in points:
        if at in around:
            continue
        lake = Lake(name, at, None, 0.0)
        if all(gap(box_of(lake), box_of(twin)) > TWIN_DEG for twin in same_name[name.text]):
            lakes.append(lake)
            same_name[name.text].append(lake)
    return lakes


def box_of(lake: Lake) -> Bounds:
    """Return a lake's bounds, or its point as a box without a size."""
    return lake.bounds or (*lake.at, *lake.at)


def lake_features(
    lakes: Iterable[Lake], watersheds: Sequence[Watershed], region: Bounds
) -> list[dict[str, object]]:
    """Build the list the map's search box reads.

    Args:
        lakes: The lakes.
        watersheds: The watersheds of the region.
        region: West, south, east, and north.

    Returns:
        One GeoJSON point per lake that is at least partly in the region, the
        largest first. The properties have the name, the kind, and the
        watershed, which is empty at sea. They also have the bounds, the area in
        acres, and the former name where those are known.
    """
    found: list[tuple[float, str, Point, dict[str, object]]] = []
    for lake in lakes:
        x, y = lake.at
        if gap(box_of(lake), region) > 0:
            continue
        basin = next((shed.name for shed in watersheds if shed.outline.contains(lake.at)), "")
        props: dict[str, object] = {"name": lake.name.text, "kind": lake.name.kind, "basin": basin}
        if lake.name.formerly:
            props["formerly"] = lake.name.formerly
        if lake.bounds is not None:
            props["bounds"] = [round(v, 4) for v in lake.bounds]
        # The table rounds the area of some ponds down to nothing.
        if lake.area_km2 > 0:
            props["acres"] = float(f"{lake.area_km2 * ACRES_PER_KM2:.3g}")
        geometry = {"type": "Point", "coordinates": [round(x, 5), round(y, 5)]}
        feature: dict[str, object] = {"type": "Feature", "properties": props, "geometry": geometry}
        found.append((-lake.area_km2, lake.name.text, lake.at, feature))
    return [feature for *_, feature in sorted(found, key=lambda item: item[:3])]


def fetch_names(state: str) -> dict[int, Name]:
    """Fetch a state's official names.

    Args:
        state: The state's two letters.

    Returns:
        The names by number.

    Raises:
        requests.RequestException: If a request fails.
        zipfile.BadZipFile: If the answer isn't an archive.
        KeyError: If the archive lacks the file.
        ValueError: If the file is malformed or has no names.
    """
    remote = io.BufferedReader(RangeFile(NAMES_URL.format(state=state)), PIECE_BYTES)
    with remote, zipfile.ZipFile(remote) as archive:
        raw = archive.read(f"Text/DomesticNames_{state}.txt")
    names = read_names(raw.decode("utf-8-sig"))
    if not names:
        raise ValueError(f"the list of names of {state} is empty")
    return names


def fetch_water(code: str) -> tuple[dict[str, Water], list[Watershed]]:
    """Fetch the bodies of water in a large watershed, and the watersheds in it.

    Args:
        code: The HUC-4 code of the large watershed.

    Returns:
        The polygons of water by identifier, and the HUC-8 watersheds.

    Raises:
        requests.RequestException: If a request fails.
        zipfile.BadZipFile: If the answer isn't an archive.
        KeyError: If the archive lacks a file.
        ValueError: If a file is malformed.
    """
    remote = io.BufferedReader(RangeFile(OUTLINES_URL.format(code=code)), PIECE_BYTES)
    with remote, zipfile.ZipFile(remote) as archive:

        def layer(name: str) -> tuple[list[dict[str, str]], list[Outline | None]]:
            rows = read_table(archive.read(f"Shape/{name}.dbf"))
            return rows, list(read_outlines(archive.read(f"Shape/{name}.shp")))

        water = read_water(*layer("NHDWaterbody"))
        sheds = zip(*layer("WBDHU8"), strict=True)
        return water, [Watershed(row["name"], outline) for row, outline in sheds if outline]


def fetch_lakes(
    states: Sequence[str], codes: Sequence[str], region: Bounds
) -> list[dict[str, object]]:
    """Fetch the named bodies of water in a region.

    Args:
        states: The states the region is in, as two letters.
        codes: The HUC-4 watersheds the region is in.
        region: West, south, east, and north.

    Returns:
        GeoJSON points, as `lake_features` builds them.

    Raises:
        requests.RequestException: If a request fails.
        zipfile.BadZipFile: If an answer isn't an archive.
        ValueError: If a file is malformed.
    """
    names: dict[int, Name] = {}
    water: dict[str, Water] = {}
    watersheds: list[Watershed] = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for part in pool.map(fetch_names, states):
            names.update(part)
        for polygons, sheds in pool.map(fetch_water, codes):
            water.update(polygons)
            watersheds += sheds
    return lake_features(match(names, water.values()), watersheds, region)
