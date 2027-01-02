"""Tests for the lake list: scripts/usgs_files.py, scripts/named_lakes.py, and the file they build.

No network. The archives are built here, in the USGS's formats.
"""

from __future__ import annotations

import io
import json
import math
import random
import struct
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_hydrology as fh  # noqa: E402  needs the scripts folder on the path
import named_lakes as nl  # noqa: E402  needs the scripts folder on the path
import usgs_files as uf  # noqa: E402  needs the scripts folder on the path

REGION = (-124.0, 36.0, -119.0, 40.0)


def square(west: float, south: float, size: float) -> list[uf.Point]:
    """Build a closed ring."""
    east, north = west + size, south + size
    return [(west, south), (west, north), (east, north), (east, south), (west, south)]


def record(*rings: list[uf.Point], kind: int = 5) -> bytes:
    """Build the content of a polygon's record."""
    points = [p for ring in rings for p in ring]
    xs, ys = zip(*points, strict=True)
    starts = [sum(len(r) for r in rings[:i]) for i in range(len(rings))]
    bounds = (min(xs), min(ys), max(xs), max(ys))
    head = struct.pack("<i4d2i", kind, *bounds, len(rings), len(points))
    places = b"".join(struct.pack("<2d", *p) for p in points)
    return head + struct.pack(f"<{len(rings)}i", *starts) + places


def shapefile(*records: bytes) -> bytes:
    """Build a .shp file."""
    body = b"".join(
        struct.pack(">2i", i, len(content) // 2) + content for i, content in enumerate(records, 1)
    )
    words = struct.pack(">i", 50 + len(body) // 2)
    return (struct.pack(">i", 9994).ljust(24, b"\0") + words).ljust(100, b"\0") + body


def table(rows: list[dict[str, str]], width: int = 40) -> bytes:
    """Build a .dbf file whose columns have one width, in the USGS's encoding."""
    names = list(rows[0])
    fields = b"".join(
        name.encode().ljust(11, b"\0") + b"C" + bytes(4) + bytes([width]) + bytes(15)
        for name in names
    )
    body = b"".join(
        b" " + b"".join(row[name].encode("cp1252").ljust(width) for name in names) for row in rows
    )
    head_bytes = 32 + len(fields) + 1
    head = b"\x03\x17\x01\x01" + struct.pack("<IHH", len(rows), head_bytes, 1 + width * len(names))
    return head.ljust(32, b"\0") + fields + b"\r" + body


def outline(*rings: list[uf.Point]) -> uf.Outline:
    """Build an outline by way of the file format."""
    (found,) = uf.read_outlines(shapefile(record(*rings)))
    assert found is not None
    return found


def water(number: int, *rings: list[uf.Point], area: float = 1.0, **over: Any) -> nl.Water:
    """Build a polygon of a lake, by default without a name."""
    fields: dict[str, Any] = {"name": "", "code": "390", **over}
    return nl.Water(number, fields["name"], fields["code"], area, outline(*rings))


def listed(text: str, at: uf.Point | None = None, feature_class: str = "Lake") -> nl.Name:
    """Build an official name, by default without a position."""
    return nl.Name(text, nl.kind_of(text, feature_class), at)


class TestOutlines:
    """Shapefiles of polygons."""

    def test_a_polygon_keeps_its_rings_and_bounds(self) -> None:
        """An island is the second ring."""
        lake, island = square(-122, 38, 1), square(-121.7, 38.3, 0.4)
        got = outline(lake, island)
        assert got.bounds == (-122, 38, -121, 39)
        assert got.rings() == [lake, island]

    def test_a_row_without_a_shape_keeps_its_place(self) -> None:
        """The table's rows are matched by position."""
        raw = shapefile(struct.pack("<i", 0), record(square(0, 0, 1), kind=15))
        first, second = uf.read_outlines(raw)
        assert first is None
        assert second is not None

    def test_a_cut_file_is_an_error_wherever_the_cut_is(self) -> None:
        """One between two records would otherwise lose lakes quietly."""
        raw = shapefile(record(square(0, 0, 1)), record(square(2, 2, 1)))
        for length in range(100, len(raw)):
            with pytest.raises(ValueError, match="cut short"):
                _ = list(uf.read_outlines(raw[:length]))

    @pytest.mark.parametrize("words", [0, 1, 5000, -1])
    def test_a_record_with_an_impossible_length_is_an_error(self, words: int) -> None:
        """It must not be read forever, or past the end."""
        raw = bytearray(shapefile(record(square(0, 0, 1))))
        struct.pack_into(">i", raw, 104, words)
        with pytest.raises(ValueError, match="cut short"):
            _ = list(uf.read_outlines(bytes(raw)))

    def test_other_files_are_errors(self) -> None:
        """Lines and points have no inside."""
        for raw in (b"", b"<html>".ljust(200)):
            with pytest.raises(ValueError, match="not a shapefile"):
                _ = list(uf.read_outlines(raw))
        with pytest.raises(ValueError, match="type 3 is not a polygon"):
            _ = list(uf.read_outlines(shapefile(record(square(0, 0, 1), kind=3))))

    @pytest.mark.parametrize("kind", [15, 25])
    def test_values_after_the_points_are_skipped(self, kind: int) -> None:
        """A PolygonZ has heights there, and a PolygonM measures."""
        content = record(square(0, 0, 1), kind=kind) + struct.pack("<7d", *range(7))
        (found,) = uf.read_outlines(shapefile(content))
        assert found is not None
        assert found.rings() == [square(0, 0, 1)]

    def test_a_slanted_edge_is_crossed_where_it_is(self) -> None:
        """A triangle 8 wide and 8 high, whose widest stretch is by its base."""
        triangle = [(0.0, 0.0), (4.0, 8.0), (8.0, 0.0), (0.0, 0.0)]
        assert uf.crossings([triangle], 2) == [1, 7]
        assert outline(triangle).middle() == pytest.approx((4, 8 * 0.5 / uf.PARALLELS))

    def test_inside_is_on_the_water(self) -> None:
        """A point on an island or past the edge is outside."""
        lake = outline(square(0, 0, 10), square(4, 4, 2))
        assert lake.contains((2, 5))
        assert lake.contains((8, 5))
        assert not lake.contains((5, 5))
        assert not lake.contains((11, 5))

    def test_the_middle_avoids_land(self) -> None:
        """The middle of a horseshoe's bounds is dry, and so is that of a ring."""
        horseshoe = outline(
            [(0, 0), (0, 9), (9, 9), (9, 0), (6, 0), (6, 7), (3, 7), (3, 0), (0, 0)]
        )
        assert not horseshoe.contains((4.5, 4.5))
        assert horseshoe.contains(horseshoe.middle())
        ring = outline(square(0, 0, 9), square(1, 1, 7))
        assert ring.contains(ring.middle())

    def test_the_middle_of_a_star_is_inside(self) -> None:
        """Stars with 5 to 40 random points, from a fixed seed."""
        rng = random.Random(7)
        for _ in range(200):
            count = rng.randint(5, 40)
            star = [
                (math.cos(turn) * reach, math.sin(turn) * reach)
                for turn in (2 * math.pi * i / count for i in range(count))
                for reach in [rng.uniform(0.05, 1)]
            ]
            shape = outline([*star, star[0]])
            assert shape.contains(shape.middle())

    def test_a_line_has_no_middle(self) -> None:
        """A polygon that encloses nothing is a fault in the data."""
        with pytest.raises(ValueError, match="no area"):
            _ = outline([(0, 0), (1, 0), (0, 0)]).middle()


class TestTables:
    """The tables beside the shapes."""

    def test_rows_are_text_by_lower_case_name(self) -> None:
        """Some layers name their columns in capitals."""
        rows = [{"GNIS_Name": "Cañada Pond", "AreaSqKm": "0.5"}, {"GNIS_Name": "", "AreaSqKm": "2"}]
        assert uf.read_table(table(rows)) == [
            {"gnis_name": "Cañada Pond", "areasqkm": "0.5"},
            {"gnis_name": "", "areasqkm": "2"},
        ]

    @pytest.mark.parametrize("keep", [10, 60, 150])
    def test_a_cut_table_is_an_error(self, keep: int) -> None:
        """Its header says how many rows there are."""
        raw = table([{"a": "1", "b": "2"}, {"a": "3", "b": "4"}])
        with pytest.raises(ValueError, match="cut short"):
            _ = uf.read_table(raw[:keep])


class Served:
    """Stands in for `requests.Session`, with one file on the server."""

    def __init__(self, raw: bytes) -> None:
        """Hold the file."""
        self.raw = raw
        self.asked: list[int] = []
        self.timeouts: list[object] = []
        self.obeys = True
        self.says_length = True
        self.status = 200

    def reply(self, content: bytes) -> Any:
        """Build a response."""
        reply = uf.requests.Response()
        reply.status_code = self.status
        reply._content = content
        if self.says_length:
            reply.headers["Content-Length"] = str(len(self.raw))
        return reply

    def head(self, _url: str, *, timeout: float, allow_redirects: bool) -> Any:
        """Answer with the length."""
        assert allow_redirects, "requests follows none for HEAD by default"
        self.timeouts.append(timeout)
        return self.reply(b"")

    def get(self, _url: str, *, headers: dict[str, str], timeout: float) -> Any:
        """Answer with the piece asked for."""
        self.timeouts.append(timeout)
        unit, _, span = headers["Range"].partition("=")
        assert unit == "bytes"
        first, last = span.split("-")
        piece = self.raw[int(first) : int(last) + 1]
        self.asked.append(len(piece))
        return self.reply(piece if self.obeys else self.raw)

    def close(self) -> None:
        """Do nothing."""


class TestRangeFile:
    """A file on a server, read in pieces."""

    @staticmethod
    def serve(monkeypatch: pytest.MonkeyPatch, raw: bytes) -> Served:
        """Put a file on the stand-in server."""
        server = Served(raw)
        monkeypatch.setattr(uf.requests, "Session", lambda: server)
        return server

    def test_one_member_is_read_without_the_others(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The river lines are most of an archive."""
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("rivers", random.Random(1).randbytes(500_000))
            archive.writestr("lakes", b"blue" * 1000)
        server = self.serve(monkeypatch, packed.getvalue())
        remote = io.BufferedReader(uf.RangeFile("u"), 8192)
        with zipfile.ZipFile(remote) as archive:
            assert archive.read("lakes") == b"blue" * 1000
        assert sum(server.asked) < 50_000
        assert set(server.timeouts) == {uf.REQUEST_TIMEOUT_S}

    def test_it_moves_and_ends_like_a_file(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Past the end there is nothing to ask for."""
        server = self.serve(monkeypatch, b"0123456789")
        remote = uf.RangeFile("u")
        assert remote.seek(-3, io.SEEK_END) == 7
        assert remote.read(10) == b"789"
        assert remote.read(10) == b""
        assert server.asked == [3]
        assert remote.seek(2) == remote.tell() == 2
        assert remote.seek(1, io.SEEK_CUR) == 3
        with pytest.raises(ValueError, match="before the start"):
            _ = remote.seek(-4, io.SEEK_CUR)

    def test_a_server_that_sends_something_else_is_an_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One without ranges would send the whole file each time."""
        server = self.serve(monkeypatch, b"0123456789")
        server.obeys = False
        with pytest.raises(ValueError, match="sent 10 bytes for 0-3"):
            _ = uf.RangeFile("u").read(4)
        server.says_length = False
        with pytest.raises(ValueError, match="no length"):
            _ = uf.RangeFile("u")

    def test_an_error_page_is_not_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """It can be as long as the piece asked for."""
        server = self.serve(monkeypatch, b"0123456789")
        remote = uf.RangeFile("u")
        server.status = 503
        with pytest.raises(uf.requests.HTTPError):
            _ = remote.read(4)
        with pytest.raises(uf.requests.HTTPError):
            _ = uf.RangeFile("u")


class TestKinds:
    """What the search box calls a place."""

    @pytest.mark.parametrize(
        ("name", "feature_class", "kind"),
        [
            ("Lake Berryessa", "Reservoir", "lake"),
            ("Haypress Pond", "Lake", "pond"),
            ("Lower Crystal Springs Reservoir", "Reservoir", "reservoir"),
            ("Bolinas Lagoon", "Bay", "lagoon"),
            ("Twin Lakes", "Reservoir", "lake"),
            ("Bay Street Reservoir", "Reservoir", "reservoir"),
            ("Lake Hill Cove", "Bay", "bay"),
            ("Pit River Arm", "Bay", "bay"),
            ("Laguna Honda", "Lake", "lake"),
            ("Thermalito Forebay", "Reservoir", "reservoir"),
            ("Drakes Estero", "Bay", "bay"),
            ("Turtle Lake", "Swamp", "lake"),
            ("Anderson Marsh", "Swamp", ""),
            ("Mowry Lake (historical)", "Lake", ""),
            ("South Yuba River", "Lake", ""),
            ("Cow Creek Forebay", "Lake", "reservoir"),
            ("Tiger Creek Afterbay", "Reservoir", "reservoir"),
            ("Salt Creek Inlet", "Bay", "bay"),
            ("Los Banos Creek", "Reservoir", ""),
            ("Mud Slough", "Lake", ""),
            ("Big Adobe Flat", "Lake", ""),
            ("Morris Dam", "Lake", ""),
            ("Ellis Fire Tank", "Reservoir", ""),
            ("El Capitan Meadow", "Lake", ""),
            ("South Lake Tahoe", "Populated Place", ""),
        ],
    )
    def test_kind(self, name: str, feature_class: str, kind: str) -> None:
        """The last telling word decides, and then the official class."""
        assert nl.kind_of(name, feature_class) == kind


HEADER = "feature_id|feature_name|feature_class|prim_lat_dec|prim_long_dec\n"


class TestNames:
    """The official list."""

    def test_all_numbers_are_kept_and_lakes_have_a_kind(self) -> None:
        """A quote mark is part of a name."""
        names = nl.read_names(
            HEADER
            + '1|"Big" Lake|Lake|38.5|-122.5\n2|Napa|Populated Place|38|-122\n3|Lost Lake|Lake||\n'
        )
        assert names[1] == nl.Name('"Big" Lake', "lake", (-122.5, 38.5))
        assert names[2].kind == ""
        assert names[3].at is None

    def test_a_renamed_lake_has_both_names(self) -> None:
        """Until the list has the new one itself."""
        row = "235569|{}|Lake|37.77|-122.47\n"
        stale = nl.read_names(HEADER + row.format("Stow Lake"))[235569]
        assert (stale.text, stale.formerly) == ("Blue Heron Lake", "Stow Lake")
        current = nl.read_names(HEADER + row.format("Blue Heron Lake"))[235569]
        assert (current.text, current.formerly) == ("Blue Heron Lake", "")


class TestMatching:
    """Names and outlines become lakes."""

    def test_the_parts_of_a_lake_are_one(self) -> None:
        """The point is on the largest part, and the bounds hold them all."""
        parts = [water(7, square(0, 0, 1), area=1), water(7, square(1.04, -1, 4), area=16)]
        (lake,) = nl.match({7: listed("Folsom Lake", (0.5, 0.5))}, parts)
        assert lake.bounds == (0, -1, 5.04, 3)
        assert lake.area_km2 == 17
        assert parts[1].outline.contains(lake.at)

    def test_a_part_far_from_the_rest_is_left_out(self) -> None:
        """Horse Lake has a pond 8 km away, which would more than double its bounds."""
        parts = [water(7, square(0, 0, 4), area=16), water(7, square(4.06, 0, 1), area=1)]
        (lake,) = nl.match({7: listed("Horse Lake")}, parts)
        assert (lake.bounds, lake.area_km2) == ((0, 0, 4, 4), 16)

    def test_a_polygon_far_from_the_official_point_is_another_lake(self) -> None:
        """Ballard Reservoir has the outline of one 75 km away."""
        name = listed("Ballard Reservoir", (5.0, 5.0))
        (lake,) = nl.match({7: name}, [water(7, square(0, 0, 1))])
        assert (lake.at, lake.bounds) == ((5.0, 5.0), None)
        (near,) = nl.match({7: listed("Ballard Reservoir", (1.04, 0))}, [water(7, square(0, 0, 1))])
        assert near.bounds == (0, 0, 1, 1)

    def test_a_name_without_an_outline_or_a_position_is_left_out(self) -> None:
        """There is nowhere to fly to."""
        assert nl.match({7: listed("Lost Lake")}, []) == []

    def test_the_official_list_decides_what_a_polygon_is(self) -> None:
        """A wide river has a polygon too, and a lake the list lacks keeps its own name."""
        names = {7: listed("Putah Creek", feature_class="Stream")}
        polygons = [
            water(7, square(0, 0, 1), name="Putah Lake"),
            water(8, square(3, 3, 1), name="Soulajule Reservoir"),
            water(9, square(6, 6, 1), name="Bear Creek"),
        ]
        (lake,) = nl.match(names, polygons)
        assert (lake.name.text, lake.name.kind) == ("Soulajule Reservoir", "reservoir")

    def test_a_name_takes_the_unnamed_outline_around_it(self) -> None:
        """The outlines lack some names, such as Lexington Reservoir's."""
        name = listed("Lexington Reservoir", (0.5, 0.5), "Reservoir")
        (lake,) = nl.match({7: name}, [water(0, square(0, 0, 1)), water(0, square(4, 4, 1))])
        assert lake.bounds == (0, 0, 1, 1)

    @pytest.mark.parametrize("code", ["390", "436", "361"])
    def test_a_lake_a_reservoir_and_a_dry_lake_can_be_around_a_name(self, code: str) -> None:
        """Two names at one place both get the outline."""
        names = {7: listed("Dry Lake", (0.5, 0.5)), 8: listed("Soda Lake", (0.5, 0.5))}
        lakes = nl.match(names, [water(0, square(0, 0, 1), code=code)])
        assert [(k.name.text, k.bounds) for k in lakes] == [
            ("Dry Lake", (0, 0, 1, 1)),
            ("Soda Lake", (0, 0, 1, 1)),
        ]

    def test_a_marsh_around_a_name_is_not_the_lake(self) -> None:
        """Its area would be given as the pond's."""
        name = listed("Heron Pond", (0.5, 0.5))
        (lake,) = nl.match({7: name}, [water(0, square(0, 0, 1), code="466")])
        assert (lake.bounds, lake.area_km2, lake.at) == (None, 0.0, (0.5, 0.5))

    def test_a_second_entry_of_a_lake_is_left_out(self) -> None:
        """One with the same name somewhere else is another lake."""
        near = [(1.015, 0.5), (-0.015, 0.5), (0.5, 1.015), (0.5, -0.015)]
        far = [(1.03, 0.5), (-0.03, 0.5), (0.5, 1.03), (0.5, -0.03)]
        twins = {8 + i: listed("Kent Lake", at) for i, at in enumerate(near + far)}
        lakes = nl.match({7: listed("Kent Lake"), **twins}, [water(7, square(0, 0, 1))])
        assert [lake.at for lake in lakes][1:] == far

    def test_a_second_entry_is_left_out_whatever_the_first_one_has(self) -> None:
        """Contra Loma Reservoir has an unnamed outline, and a cove none."""
        names = {
            7: listed("Buck Lake", (1.015, 0.5)),
            8: listed("Buck Lake", (0.5, 0.5)),
            9: listed("Smith Cove", (5.0, 5.0), "Bay"),
            10: listed("Smith Cove", (5.01, 5.0), "Bay"),
        }
        lakes = nl.match(names, [water(0, square(0, 0, 1))])
        assert [(k.name.text, k.bounds) for k in lakes] == [
            ("Buck Lake", (0, 0, 1, 1)),
            ("Smith Cove", None),
        ]

    def test_a_place_that_is_no_lake_is_left_out(self) -> None:
        """The list has the towns too."""
        names = {7: listed("Lake City", (0.5, 0.5), "Populated Place")}
        assert nl.match(names, [water(0, square(0, 0, 1))]) == []

    def test_a_polygon_in_two_downloads_counts_once(self) -> None:
        """A lake on a divide would have twice its area."""
        row = {"permanent_": "x", "gnis_id": "00007", "gnis_name": "A", "ftype": "390",
               "areasqkm": "1.5"}  # fmt: skip
        shape = outline(square(0, 0, 1))
        both = nl.read_water([row, {**row, "gnis_id": ""}, row], [shape, None, shape])
        assert [(w.name_id, w.area_km2) for w in both.values()] == [(7, 1.5)]
        with pytest.raises(ValueError, match="argument"):
            _ = nl.read_water([row], [])


class TestFeatures:
    """What the map gets."""

    def test_the_largest_is_first_and_the_region_is_the_limit(self) -> None:
        """The box lists the largest first among those with one name."""
        sheds = [nl.Watershed("Upper Putah", outline(square(-123, 38, 1)))]
        at = (-122.123456789, 38.987654321)
        box = (-122.2, 38.9, -122.1, 39.0)
        lakes = [
            nl.Lake(listed("Mud Lake"), (-121.0, 37.0), None, 0.0),
            nl.Lake(nl.Name("Mud Lake", "lake", at, "Old Lake"), at, box, 73.19),
            nl.Lake(listed("Mud Lake"), (-118.0, 37.0), (-118.9, 37.0, -118.0, 37.1), 99.0),
            nl.Lake(listed("Mud Lake"), (-118.0, 37.0), None, 0.0),
            nl.Lake(listed("Tiny Pond"), (-121.0, 37.0), box, 0.0),
            nl.Lake(listed("Pond"), (-121.0, 37.0), None, 0.004),
        ]
        built = nl.lake_features(lakes, sheds, REGION)
        first, small, second, third = (f["properties"] for f in built)
        assert small == {"name": "Pond", "kind": "pond", "basin": "", "acres": 0.988}
        assert first == {
            "name": "Mud Lake", "kind": "lake", "basin": "Upper Putah", "formerly": "Old Lake",
            "bounds": [-122.2, 38.9, -122.1, 39.0], "acres": 18100.0,
        }  # fmt: skip
        assert second == {"name": "Mud Lake", "kind": "lake", "basin": ""}
        assert third == {"name": "Tiny Pond", "kind": "pond", "basin": "", "bounds": list(box)}
        assert built[0]["type"] == "Feature"
        assert built[0]["geometry"] == {"type": "Point", "coordinates": [-122.12346, 38.98765]}


    def test_a_lake_partly_in_the_region_is_in_the_list(self) -> None:
        """The middle of Trinity Lake is north of the region and its dam is not."""
        for box in ((-122.0, 39.9, -121.0, 41.0), (-124.5, 37.0, -123.9, 37.2)):
            lake = nl.Lake(listed("Trinity Lake"), (box[0], box[3]), box, 63.0)
            assert len(nl.lake_features([lake], [], REGION)) == 1


def archive_of(files: dict[str, bytes]) -> bytes:
    """Build a ZIP file."""
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    return packed.getvalue()


def serve_downloads(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Stand in for the USGS, and return the files it has by address."""
    empty = {"permanent_": "", "gnis_id": "", "gnis_name": "", "ftype": "390", "areasqkm": "1"}
    lake = {**empty, "permanent_": "a", "gnis_id": "00000007", "gnis_name": "Lake Merritt"}
    server = {
        nl.NAMES_URL.format(state="CA"): archive_of(
            {
                "Text/DomesticNames_CA.txt": (
                    "\ufeff" + HEADER + "7|Lake Merritt|Lake|37.8|-122.25\n"
                ).encode()
            }
        ),
        nl.NAMES_URL.format(state="NV"): archive_of(
            {"Text/DomesticNames_NV.txt": (HEADER + "8|Agate Bay|Bay|39.2|-120\n").encode()}
        ),
        nl.OUTLINES_URL.format(code="1805"): archive_of(
            {
                "Shape/NHDWaterbody.dbf": table([lake]),
                "Shape/NHDWaterbody.shp": shapefile(record(square(-122.26, 37.8, 0.01))),
                "Shape/WBDHU8.dbf": table([{"huc8": "18050004", "name": "San Francisco Bay"}]),
                "Shape/WBDHU8.shp": shapefile(record(square(-123, 37, 1))),
            }
        ),
        nl.OUTLINES_URL.format(code="1605"): archive_of(
            {
                "Shape/NHDWaterbody.dbf": table([{**empty, "permanent_": "b"}]),
                "Shape/NHDWaterbody.shp": shapefile(record(square(-119.5, 39, 0.01))),
                "Shape/WBDHU8.dbf": table([{"huc8": "16050101", "name": "Lake Tahoe"}]),
                "Shape/WBDHU8.shp": shapefile(record(square(-120.5, 38.7, 1))),
            }
        ),
    }
    monkeypatch.setattr(nl, "RangeFile", lambda url: io.BytesIO(server[url]))
    basins = {"18050004": "San Francisco Bay", "18050001": "Suisun Bay", "16050101": "Lake Tahoe"}
    monkeypatch.setattr(fh, "watershed_names", lambda: basins)
    return server


@pytest.mark.parametrize("fault", ["no names", "no archive", "a watershed short"])
def test_a_faulty_download_leaves_the_file_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    """A list built from part of the data would look whole."""
    server = serve_downloads(monkeypatch)
    url, error, text = {
        "no names": (nl.NAMES_URL.format(state="NV"), ValueError, "names of NV is empty"),
        "no archive": (nl.NAMES_URL.format(state="NV"), zipfile.BadZipFile, "not a zip"),
        "a watershed short": (nl.OUTLINES_URL.format(code="1605"), ValueError, "argument"),
    }[fault]
    if fault == "no names":
        server[url] = archive_of({"Text/DomesticNames_NV.txt": HEADER.encode()})
    elif fault == "no archive":
        server[url] = b"<html>Service unavailable</html>"
    else:
        with zipfile.ZipFile(io.BytesIO(server[url])) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        server[url] = archive_of({**files, "Shape/WBDHU8.shp": shapefile()})
    shipped = tmp_path / "lakes-norcal.json"
    _ = shipped.write_text("as it was")
    with pytest.raises(error, match=text):
        _ = fh.main(["lakes", "--out", str(tmp_path)])
    assert shipped.read_text() == "as it was"


def test_the_downloads_become_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each state and each large watershed of the region is read."""
    _ = serve_downloads(monkeypatch)
    assert fh.main(["lakes", "--out", str(tmp_path)]) == 0
    (built,) = tmp_path.iterdir()
    assert built.name == "lakes-norcal.json"
    props = [f["properties"] for f in json.loads(built.read_bytes())["features"]]
    assert [(p["name"], p["kind"], p["basin"]) for p in props] == [
        ("Lake Merritt", "lake", "San Francisco Bay"),
        ("Agate Bay", "bay", "Lake Tahoe"),
    ]


class TestShippedFile:
    """The file in the repository."""

    @pytest.fixture(scope="class")
    def lakes(self) -> list[dict[str, Any]]:
        """Read the lake list."""
        raw = (ROOT / "frontend" / "static" / "data" / "lakes-norcal.json").read_bytes()
        assert len(raw) < 1_000_000
        features: list[dict[str, Any]] = json.loads(raw)["features"]
        return features

    def test_each_entry_can_be_shown(self, lakes: list[dict[str, Any]]) -> None:
        """Each has a name and a kind, and its point is in its bounds and the region."""
        for lake in lakes:
            props, (x, y) = lake["properties"], lake["geometry"]["coordinates"]
            assert props["name"]
            assert props["kind"] in {"lake", "pond", "reservoir", "lagoon", "bay"}
            box = tuple(props.get("bounds", (x, y, x, y)))
            assert nl.gap((x, y, x, y), box) < 1e-4, props["name"]
            assert nl.gap(box, fh.REGION_BOUNDS) < 1e-4, props["name"]
        # Only a place at sea has no watershed.
        assert sum(not lake["properties"]["basin"] for lake in lakes) <= 10
        areas = [lake["properties"].get("acres", 0) for lake in lakes]
        assert areas == sorted(areas, reverse=True)

    def test_well_known_ones_are_there(self, lakes: list[dict[str, Any]]) -> None:
        """Large and small, from the coast to the Sierra."""
        names = {lake["properties"]["name"] for lake in lakes}
        for name in (
            "Lake Tahoe", "Shasta Lake", "Trinity Lake", "Clear Lake", "Lake Berryessa",
            "Mono Lake", "San Luis Reservoir", "Lexington Reservoir", "Mirror Lake",
            "Lower Crystal Springs Reservoir", "Lake Merritt", "Lake Merced", "Blue Heron Lake",
            "Laguna Honda", "Haypress Pond", "Bolinas Lagoon", "Tomales Bay", "San Francisco Bay",
        ):  # fmt: skip
            assert name in names

    def test_the_areas_are_right(self, lakes: list[dict[str, Any]]) -> None:
        """Within a tenth of the published areas at full pool, in acres."""
        acres: dict[str, float | None] = {}
        for lake in lakes:
            acres.setdefault(lake["properties"]["name"], lake["properties"].get("acres"))
        for name, published in (
            ("Lake Tahoe", 122_000),
            ("Lake Merritt", 140),
            ("Mono Lake", 45_000),
        ):
            assert acres[name] == pytest.approx(published, rel=0.1)

    def test_few_read_the_same_in_the_search_box(self, lakes: list[dict[str, Any]]) -> None:
        """Two pairs without an area did, of 2,503."""
        rows = Counter(
            tuple(lake["properties"].get(k) for k in ("name", "basin", "acres")) for lake in lakes
        )
        assert sum(n for n in rows.values() if n > 1) <= 6
