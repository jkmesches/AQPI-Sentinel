"""Build the map's river lines and its lists of dams and lakes from federal data.

Writes `rivers-norcal.json`, `river-names-norcal.json`, `dams-norcal.json`, and
`lakes-norcal.json` in `frontend/static/data`. Run from anywhere in the repo:

    python scripts/fetch_hydrology.py

Rivers come from the USGS copy of NHDPlus V2, whose COMIDs are the ones the
stream gauge list uses. Dams come from the Corps of Engineers' National
Inventory of Dams. Lakes come from two other USGS products, which
`named_lakes.py` describes. All change rarely, so a run a year is enough. The
rivers take about five minutes, because the service needs 10 to 30 s for each
page.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from named_lakes import fetch_lakes

USGS_URL = "https://api.water.usgs.gov/fabric/pygeoapi/collections"
RIVERS_URL = f"{USGS_URL}/nhdflowline_network/items"
# The 2020 watersheds, because the 2025 ones have codes the rivers don't use.
WATERSHEDS_URL = f"{USGS_URL}/wbd08_20201026/items"
DAMS_URL = (
    "https://geospatial.sec.usace.army.mil/dls/rest/services/NID"
    "/National_Inventory_of_Dams_Public_Service/FeatureServer/0/query"
)

# West, south, east, north in degrees. It holds all the stream gauges, and it
# reaches north to Shasta and Trinity, which feed the rivers the gauges are on.
REGION_BOUNDS = (-124.3, 35.5, -118.95, 40.9)
REGION = ",".join(map(str, REGION_BOUNDS))
REGION_STATES = ("CA", "NV")

REPO = Path(__file__).resolve().parent.parent
GAUGE_LIST = REPO / "backend" / "reference" / "stream_sites.csv"
DATA_DIR = REPO / "frontend" / "static" / "data"

PAGE_SIZE = 1000  # the river service's limit
WORKERS = 4
REQUEST_TIMEOUT_S = 120
MAX_PAGES = 200

RIVER_FIELDS = "comid,gnis_name,streamorde,levelpathi,hydroseq,ftype,reachcode"
DAM_FIELDS = (
    "NIDID,NAME,OTHER_NAMES,RIVER_OR_STREAM,NID_STORAGE,NID_HEIGHT,YEAR_COMPLETED,"
    "PRIMARY_PURPOSE,IS_ASSOCIATED_STRUCTURE"
)

MIN_ORDER = 2
# A stream of a lower order is drawn only if it has a name.
MIN_UNNAMED_ORDER = 3
UNDRAWN_TYPES = frozenset({"Coastline", "Pipeline"})
# The service has no name for the 48 km from Folsom Lake to the Sacramento River.
PATH_NAMES = {10005155: "American River"}
# The most unnamed reaches to follow from a river's end to the river it joins.
MAX_UNNAMED_REACHES = 200
# The inventory keeps a dam that is gone, with a note in its name.
GONE_DAM = re.compile(r"\((deleted|breached)\)", re.IGNORECASE)

# About 33 m, which is 1 px at zoom 12.
SIMPLIFY_DEG = 0.0003
DECIMALS = 4  # about 11 m

# The map stalls on a file that is too large, and nothing else would report it.
MAX_RAW_BYTES = 6_000_000

Point = tuple[float, float]


@dataclass(frozen=True)
class Reach:
    """One stretch of a river between two confluences."""

    comid: int
    name: str
    order: int
    path: int
    """The river the reach belongs to, as NHDPlus numbers them."""
    sequence: int
    """The position along the river, which falls in the direction of flow."""
    basin: str
    """The code of the HUC-8 watershed the reach is in."""
    line: tuple[Point, ...]


@dataclass(frozen=True)
class Course:
    """Which river a named reach is part of, and where that river goes."""

    number: int
    """Shared by the reaches of one river, from 1."""
    basin: str
    """The code of the watershed the river ends in."""
    into: str
    """The river it flows into, or an empty string."""


# A stream without a name.
UNNAMED = Course(0, "", "")


@dataclass
class River:
    """The lines of one river that have the same stream order."""

    name: str
    order: int
    course: Course
    lines: list[list[Point]]


def get_json(url: str, params: Mapping[str, str]) -> dict[str, object]:
    """Fetch one JSON object.

    Args:
        url: Where to fetch it.
        params: The query.

    Returns:
        The decoded object.

    Raises:
        requests.RequestException: If the request fails.
        ValueError: If the answer isn't an object, or is an ArcGIS error, which
            comes with HTTP 200.
    """
    response = requests.get(url, params=dict(params), timeout=REQUEST_TIMEOUT_S)
    response.raise_for_status()
    body: object = response.json()
    if not isinstance(body, dict) or "error" in body:
        raise ValueError(f"{url} answered {str(body)[:200]}")
    return body


def features_of(body: Mapping[str, object]) -> list[dict[str, object]]:
    """Return the features of a collection.

    Args:
        body: A decoded FeatureCollection.

    Returns:
        Its features.

    Raises:
        ValueError: If there is no list of objects.
    """
    features = body.get("features")
    if not isinstance(features, list) or not all(isinstance(f, dict) for f in features):
        raise ValueError("the answer has no list of features")
    return features


def parts_of(feature: Mapping[str, object]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a feature into its properties and its geometry.

    Args:
        feature: A GeoJSON feature.

    Returns:
        The properties and the geometry.

    Raises:
        TypeError: If either is missing.
    """
    props, geometry = feature.get("properties"), feature.get("geometry")
    if not isinstance(props, dict) or not isinstance(geometry, dict):
        raise TypeError(f"feature without properties or geometry: {str(feature)[:200]}")
    return props, geometry


def fetch_reaches(condition: str) -> list[Reach]:
    """Fetch the reaches in the region that meet a condition.

    Args:
        condition: A CQL filter.

    Returns:
        The reaches that can be drawn.

    Raises:
        requests.RequestException: If a request fails.
        ValueError: If an answer is malformed, or the pages don't add up to the
            number of reaches the service reported.
    """
    query = {
        "f": "json",
        "bbox": REGION,
        "filter": condition,
        "properties": RIVER_FIELDS,
        "sortby": "comid",
    }
    total = get_json(RIVERS_URL, {**query, "limit": "1"}).get("numberMatched")
    if not isinstance(total, int) or total > MAX_PAGES * PAGE_SIZE:
        raise ValueError(f"the service reports {total!r} reaches")

    def page(offset: int) -> list[dict[str, object]]:
        return features_of(
            get_json(RIVERS_URL, {**query, "limit": str(PAGE_SIZE), "offset": str(offset)})
        )

    with ThreadPoolExecutor(WORKERS) as pool:
        features = [f for batch in pool.map(page, range(0, total, PAGE_SIZE)) for f in batch]
    reaches = {f.get("id"): parse_reach(f) for f in features}
    if len(reaches) != total:
        raise ValueError(f"expected {total} reaches, got {len(reaches)}")
    return [r for r in reaches.values() if r is not None]


def parse_reach(feature: Mapping[str, object]) -> Reach | None:
    """Turn a feature into a reach.

    Args:
        feature: A feature from the river service.

    Returns:
        The reach, or None for a coastline or a pipeline.

    Raises:
        KeyError: If a field is missing.
        ValueError: If the reach has more than one line.
    """
    props, geometry = parts_of(feature)
    if props["ftype"] in UNDRAWN_TYPES:
        return None
    lines = geometry["coordinates"]
    if geometry["type"] != "MultiLineString" or len(lines) != 1:
        raise ValueError(f"reach {props['comid']} is not one line")
    path = int(props["levelpathi"])
    return Reach(
        comid=int(props["comid"]),
        name=str(props["gnis_name"] or "").strip() or PATH_NAMES.get(path, ""),
        order=int(props["streamorde"]),
        path=path,
        sequence=int(props["hydroseq"]),
        basin=str(props["reachcode"])[:8],
        line=tuple((float(p[0]), float(p[1])) for p in lines[0]),
    )


def gauge_reaches(path: Path) -> set[int]:
    """Read which reaches have a river gauge.

    Args:
        path: The stream gauge list.

    Returns:
        Their COMIDs.

    Raises:
        OSError: If the list can't be read.
        KeyError: If a column is missing.
    """
    with path.open(newline="", encoding="utf-8") as handle:
        return {int(row["COMID"]) for row in csv.DictReader(handle) if row["Kind"] == "river"}


def drawn(reaches: Iterable[Reach], gauged_paths: set[int]) -> list[Reach]:
    """Choose the reaches the map draws.

    Args:
        reaches: The candidates.
        gauged_paths: Rivers with a gauge, which are drawn whatever their size.

    Returns:
        The chosen reaches, each once.
    """
    chosen = {
        r.comid: r
        for r in reaches
        if r.order >= MIN_UNNAMED_ORDER or r.name or r.path in gauged_paths
    }
    return list(chosen.values())


def number_rivers(reaches: Sequence[Reach]) -> dict[int, Course]:
    """Tell apart the rivers that have the same name.

    Reaches with one name that touch are one river, which takes in its side
    channels. The dozens of Dry Creeks don't touch.

    Args:
        reaches: The reaches to draw.

    Returns:
        The river of each named reach, by the reach's COMID.
    """
    named = [r for r in reaches if r.name]
    touching: dict[tuple[str, Point], list[Reach]] = defaultdict(list)
    for reach in named:
        for end in (reach.line[0], reach.line[-1]):
            touching[reach.name, end].append(reach)
    starting: dict[Point, list[Reach]] = defaultdict(list)
    for reach in reaches:
        starting[reach.line[0]].append(reach)
    courses: dict[int, Course] = {}
    number = 0
    for start in named:
        if start.comid in courses:
            continue
        number += 1
        river = connected(start, touching)
        mouth = min(river, key=lambda r: r.sequence)
        course = Course(number, mouth.basin, next_river(mouth, starting))
        courses.update((r.comid, course) for r in river)
    return courses


def next_river(mouth: Reach, starting: Mapping[Point, list[Reach]]) -> str:
    """Follow the flow from a river's last reach to the next named river.

    Args:
        mouth: The last reach.
        starting: The reaches that start at a point.

    Returns:
        The river's name, or an empty string where there is none on the map.
    """
    reach = mouth
    for _ in range(MAX_UNNAMED_REACHES):
        below = [r for r in starting.get(reach.line[-1], ()) if r.sequence < reach.sequence]
        if not below:
            return ""
        # The main channel, where the river splits.
        reach = max(below, key=lambda r: (r.order, r.sequence))
        if reach.name:
            return reach.name
    return ""


def connected(start: Reach, touching: Mapping[tuple[str, Point], list[Reach]]) -> list[Reach]:
    """Collect the reaches that join a reach under the same name.

    Args:
        start: The first reach.
        touching: The reaches that end at a point, by name and point.

    Returns:
        The reaches, with the first one.
    """
    river, queue = {start.comid: start}, [start]
    while queue:
        reach = queue.pop()
        for end in (reach.line[0], reach.line[-1]):
            for other in touching.get((reach.name, end), ()):
                if other.comid not in river:
                    river[other.comid] = other
                    queue.append(other)
    return list(river.values())


def join(reaches: Sequence[Reach]) -> list[River]:
    """Join the reaches of a river into longer lines.

    Longer lines make the file smaller and leave room for a name along them.

    Args:
        reaches: The reaches to draw.

    Returns:
        The rivers, with each line in the direction of flow.
    """
    courses = number_rivers(reaches)
    groups: dict[tuple[int, int, int], list[Reach]] = defaultdict(list)
    for reach in reaches:
        number = courses.get(reach.comid, UNNAMED).number
        groups[number, reach.order, reach.path].append(reach)
    rivers: dict[tuple[int, int], River] = {}
    for (number, order, _), parts in sorted(groups.items()):
        course = courses.get(parts[0].comid, UNNAMED)
        river = rivers.setdefault((number, order), River(parts[0].name, order, course, lines=[]))
        for part in sorted(parts, key=lambda r: -r.sequence):
            if river.lines and river.lines[-1][-1] == part.line[0]:
                river.lines[-1].extend(part.line[1:])
            else:
                river.lines.append(list(part.line))
    return list(rivers.values())


def simplify(line: Sequence[Point], tolerance: float) -> list[Point]:
    """Drop the points that hardly change a line's shape (Douglas-Peucker).

    Args:
        line: At least two points.
        tolerance: The largest distance the line may move, in its own units.

    Returns:
        The points to keep, with both ends.

    Raises:
        ValueError: If there are fewer than two points.
    """
    if len(line) < 2:
        raise ValueError("a line needs two points")
    keep = {0, len(line) - 1}
    spans = [(0, len(line) - 1)]
    while spans:
        first, last = spans.pop()
        if last - first < 2:
            continue
        offsets = [_offset(p, line[first], line[last]) for p in line[first + 1 : last]]
        worst = max(offsets)
        if worst > tolerance:
            far = first + 1 + offsets.index(worst)
            keep.add(far)
            spans += [(first, far), (far, last)]
    return [line[i] for i in sorted(keep)]


def _offset(point: Point, start: Point, end: Point) -> float:
    """Measure how far a point is from a segment.

    Args:
        point: The point.
        start: One end of the segment.
        end: The other end.

    Returns:
        The distance, in the units of the points.
    """
    dx, dy = end[0] - start[0], end[1] - start[1]
    length2 = dx * dx + dy * dy
    along = 0.0
    if length2 > 0:
        along = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length2
        along = min(1.0, max(0.0, along))
    return math.dist(point, (start[0] + along * dx, start[1] + along * dy))


def watershed_names() -> dict[str, str]:
    """Fetch the names of the watersheds in the region.

    Returns:
        The name for each HUC-8 code.

    Raises:
        requests.RequestException: If the request fails.
        ValueError: If the answer is malformed or was cut short.
    """
    query = {"f": "json", "bbox": REGION, "limit": str(PAGE_SIZE), "properties": "huc8,name"}
    answer = get_json(WATERSHEDS_URL, {**query, "skipGeometry": "true"})
    names: dict[str, str] = {}
    for feature in features_of(answer):
        props = feature.get("properties")
        if not isinstance(props, dict):
            raise TypeError("a watershed has no properties")
        names[str(props["huc8"])] = str(props["name"])
    if not names or len(names) != answer.get("numberMatched"):
        raise ValueError(f"expected {answer.get('numberMatched')!r} watersheds, got {len(names)}")
    return names


def river_features(rivers: Iterable[River]) -> list[dict[str, object]]:
    """Build the map's river lines.

    Args:
        rivers: The rivers to draw.

    Returns:
        GeoJSON features with a stream order, and a name where there is one.
    """
    features: list[dict[str, object]] = []
    for river in rivers:
        props: dict[str, object] = {"order": river.order}
        if river.name:
            props["name"] = river.name
        lines = [
            [[round(x, DECIMALS), round(y, DECIMALS)] for x, y in simplify(line, SIMPLIFY_DEG)]
            for line in river.lines
        ]
        geometry = {"type": "MultiLineString", "coordinates": lines}
        features.append({"type": "Feature", "properties": props, "geometry": geometry})
    return features


def name_features(rivers: Iterable[River], basins: Mapping[str, str]) -> list[dict[str, object]]:
    """Build the list the map's search box reads, without the river lines.

    Args:
        rivers: The rivers on the map.
        basins: Watershed names by HUC-8 code.

    Returns:
        One GeoJSON point per named river, larger ones first. The point is on
        the river's longest line, and the properties have the name, the
        watershed the river ends in, the river it flows into, and its bounds.
    """
    sizes: dict[int, list[River]] = defaultdict(list)
    for river in rivers:
        if river.name:
            sizes[river.course.number].append(river)
    found: list[tuple[int, int, dict[str, object]]] = []
    for number, parts in sizes.items():
        lines = [line for part in parts for line in part.lines]
        xs, ys = zip(*(point for line in lines for point in line), strict=True)
        longest = max(lines, key=len)
        bounds = [round(v, DECIMALS) for v in (min(xs), min(ys), max(xs), max(ys))]
        middle = [round(v, DECIMALS) for v in longest[len(longest) // 2]]
        course = parts[0].course
        props = {
            "name": parts[0].name,
            "basin": basins.get(course.basin, ""),
            "into": course.into,
            "bounds": bounds,
        }
        geometry = {"type": "Point", "coordinates": middle}
        feature: dict[str, object] = {"type": "Feature", "properties": props, "geometry": geometry}
        found.append((-max(p.order for p in parts), number, feature))
    return [feature for *_, feature in sorted(found, key=lambda item: item[:2])]


def dam_features(raw: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """Build the map's dams, largest first.

    Leaves out the dikes and saddle dams that the inventory lists as part of
    another dam, since each repeats the storage of the whole reservoir, and the
    dams that are gone.

    Args:
        raw: Features from the inventory.

    Returns:
        GeoJSON features. Storage is in acre-feet and height in feet, as in the
        inventory, and a value it doesn't have is null.

    Raises:
        TypeError: If a dam has no position.
        ValueError: If a dam has no name.
    """
    dams: list[tuple[float, dict[str, object]]] = []
    for feature in raw:
        props, geometry = parts_of(feature)
        if props["IS_ASSOCIATED_STRUCTURE"] == "Yes":
            continue
        name = tidy(props["NAME"])
        if not name:
            raise ValueError(f"dam {props['NIDID']} has no name")
        if GONE_DAM.search(name):
            continue
        shown = {
            "name": name,
            "also": tidy(props["OTHER_NAMES"]),
            "river": tidy(props["RIVER_OR_STREAM"]),
            "storage_af": props["NID_STORAGE"],
            "height_ft": props["NID_HEIGHT"],
            "year": props["YEAR_COMPLETED"],
            "purpose": tidy(props["PRIMARY_PURPOSE"]),
        }
        x, y = geometry["coordinates"]
        point = {"type": "Point", "coordinates": [round(x, 5), round(y, 5)]}
        dam: dict[str, object] = {"type": "Feature", "properties": shown, "geometry": point}
        dams.append((float(props["NID_STORAGE"] or 0), dam))
    dams.sort(key=lambda pair: -pair[0])
    return [dam for _, dam in dams]


def tidy(text: str | None) -> str:
    """Clean up a name from the inventory, which pads some and misuses backticks.

    Args:
        text: The name, if there is one.

    Returns:
        The name with single spaces, or an empty string.
    """
    return " ".join((text or "").replace("`", "'").split())


def write_collection(features: list[dict[str, object]], path: Path) -> None:
    """Write a FeatureCollection and print its size.

    Args:
        features: What to write.
        path: Where to write it.

    Raises:
        ValueError: If there is nothing to write, or too much for the map, or a
            number that JSON doesn't have.
        OSError: If the file can't be written.
    """
    collection = {"type": "FeatureCollection", "features": features}
    text = json.dumps(collection, separators=(",", ":"), allow_nan=False)
    raw = text.encode("utf-8")
    if not features or len(raw) > MAX_RAW_BYTES:
        raise ValueError(f"{path.name}: {len(features)} features in {len(raw)} bytes")
    _ = path.write_bytes(raw)
    zipped = len(gzip.compress(raw))
    print(
        f"{path.name}: {len(features)} features, {len(raw) / 1e6:.2f} MB, "
        f"{zipped / 1e6:.2f} MB compressed"
    )


def fetch_rivers() -> list[Reach]:
    """Fetch the reaches to draw, with the whole river at each gauge.

    Returns:
        The reaches.

    Raises:
        requests.RequestException: If a request fails.
        ValueError: If an answer is malformed.
    """
    reaches = fetch_reaches(f"streamorde >= {MIN_ORDER}")
    gauged = gauge_reaches(GAUGE_LIST)
    missing = sorted(gauged - {r.comid for r in reaches})
    if missing:
        reaches += fetch_reaches(f"comid IN ({','.join(map(str, missing))})")
    return drawn(reaches, {r.path for r in reaches if r.comid in gauged})


def fetch_dams() -> list[dict[str, object]]:
    """Fetch the inventory's dams in the region.

    Returns:
        The features as the inventory gives them.

    Raises:
        requests.RequestException: If the request fails.
        ValueError: If the answer is malformed or was cut short.
    """
    query = {
        "where": "1=1",
        "geometry": REGION,
        "geometryType": "esriGeometryEnvelope",
        "inSR": "4326",
        "outSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
    }
    total = get_json(DAMS_URL, {**query, "returnCountOnly": "true", "f": "json"}).get("count")
    dams = features_of(get_json(DAMS_URL, {**query, "outFields": DAM_FIELDS, "f": "geojson"}))
    if len(dams) != total:
        raise ValueError(f"expected {total!r} dams, got {len(dams)}, so the region needs pages")
    return dams


def main(argv: Sequence[str]) -> int:
    """Build the files of one kind, or all of them.

    Args:
        argv: The arguments after the program name.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(description="Build the map's rivers, dams, and lakes.")
    _ = parser.add_argument("only", nargs="?", choices=("rivers", "dams", "lakes"))
    _ = parser.add_argument("--out", type=Path, default=DATA_DIR, help="output folder")
    args = parser.parse_args(argv)
    if args.only in {None, "dams"}:
        write_collection(dam_features(fetch_dams()), args.out / "dams-norcal.json")
    if args.only in {None, "lakes"}:
        codes = sorted({code[:4] for code in watershed_names()})
        lakes = fetch_lakes(REGION_STATES, codes, REGION_BOUNDS)
        write_collection(lakes, args.out / "lakes-norcal.json")
    if args.only in {None, "rivers"}:
        rivers = join(fetch_rivers())
        names = name_features(rivers, watershed_names())
        write_collection(river_features(rivers), args.out / "rivers-norcal.json")
        write_collection(names, args.out / "river-names-norcal.json")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
