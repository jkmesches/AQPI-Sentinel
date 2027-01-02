"""Tests for scripts/fetch_hydrology.py and the map files it builds. No network."""

from __future__ import annotations

import csv
import json
import math
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_hydrology as fh  # noqa: E402  needs the scripts folder on the path

DATA = ROOT / "frontend" / "static" / "data"


def reach(comid: int, line: list[tuple[float, float]], **over: Any) -> fh.Reach:
    """Build a reach, by default of an unnamed stream of order 3."""
    fields: dict[str, Any] = {
        "name": "", "order": 3, "path": 1, "sequence": 100 - comid, "basin": "18010110",
    }  # fmt: skip
    return fh.Reach(comid=comid, line=tuple(line), **{**fields, **over})


def feature(comid: int, **over: Any) -> dict[str, object]:
    """Build a feature as the river service sends it."""
    props = {
        "comid": comid, "gnis_name": " ", "streamorde": 3.0, "levelpathi": 7.0,
        "hydroseq": 9.0, "ftype": "StreamRiver", "reachcode": "18010110000123",
    }  # fmt: skip
    lines = [[[-122.0, 38.0, 0.0], [-122.1, 38.1, 0.0]]]
    return {
        "id": comid,
        "properties": {**props, **over},
        "geometry": {"type": "MultiLineString", "coordinates": lines},
    }


def dam(name: str | None, storage: float | None, **over: Any) -> dict[str, object]:
    """Build a feature as the dam inventory sends it."""
    props = {
        "NIDID": "CA1", "NAME": name, "OTHER_NAMES": None, "RIVER_OR_STREAM": "Cache Creek     ",
        "NID_STORAGE": storage, "NID_HEIGHT": 40, "YEAR_COMPLETED": None,
        "PRIMARY_PURPOSE": None, "IS_ASSOCIATED_STRUCTURE": "No",
    }  # fmt: skip
    point = {"type": "Point", "coordinates": [-122.1234567, 38.7654321]}
    return {"properties": {**props, **over}, "geometry": point}


class TestReaches:
    """The river service's answers."""

    def test_a_feature_becomes_a_reach(self) -> None:
        """The blank name the service sends for an unnamed stream is empty."""
        got = fh.parse_reach(feature(5))
        assert got is not None
        assert (got.comid, got.name, got.order, got.basin) == (5, "", 3, "18010110")
        assert got.line == ((-122.0, 38.0), (-122.1, 38.1))

    @pytest.mark.parametrize("kind", ["Coastline", "Pipeline"])
    def test_what_is_not_a_river_is_left_out(self, kind: str) -> None:
        """The ocean's edge is not a river."""
        assert fh.parse_reach(feature(5, ftype=kind)) is None

    def test_a_malformed_reach_is_an_error(self) -> None:
        """A silent skip would leave a gap in a river."""
        with pytest.raises(TypeError):
            fh.parse_reach({"id": 5, "properties": {}, "geometry": None})
        split = feature(5)
        split["geometry"] = {"type": "MultiLineString", "coordinates": [[], []]}
        with pytest.raises(ValueError, match="not one line"):
            fh.parse_reach(split)

    def test_pages_are_read_to_the_end(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """All the pages are asked for, and each reach is kept once."""
        everything = [feature(n) for n in range(2500)]

        def serve(_url: str, params: dict[str, str]) -> dict[str, object]:
            first = int(params.get("offset", "0"))
            page = everything[first : first + int(params["limit"])]
            return {"numberMatched": len(everything), "features": page}

        monkeypatch.setattr(fh, "get_json", serve)
        assert sorted(r.comid for r in fh.fetch_reaches("x")) == list(range(2500))

    def test_a_short_answer_is_an_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A page that repeats another would otherwise lose rivers quietly."""

        def serve(_url: str, params: dict[str, str]) -> dict[str, object]:
            page = [feature(n) for n in range(int(params["limit"]))]
            return {"numberMatched": 2000, "features": page}

        monkeypatch.setattr(fh, "get_json", serve)
        with pytest.raises(ValueError, match="expected 2000 reaches, got 1000"):
            fh.fetch_reaches("x")

    def test_a_gauged_creek_is_drawn_whatever_its_size(self) -> None:
        """Small unnamed streams are left out unless a gauge is on them."""
        line = [(0.0, 0.0), (1.0, 1.0)]
        small = reach(1, line, order=2, path=1)
        gauged = reach(2, line, order=1, path=2)
        named = reach(3, line, order=2, path=3, name="Dry Creek")
        chosen = fh.drawn([small, gauged, named, reach(4, line, path=4), named], {2})
        assert [r.comid for r in chosen] == [2, 3, 4]


class TestJoining:
    """Reaches become rivers."""

    def test_reaches_join_in_the_direction_of_flow(self) -> None:
        """Three reaches end to end are one line, whatever order they come in."""
        a = reach(1, [(0, 0), (1, 0)], name="Long River")
        b = reach(2, [(1, 0), (2, 0)], name="Long River")
        c = reach(3, [(2, 0), (3, 1)], name="Long River")
        (river,) = fh.join([c, a, b])
        assert river.lines == [[(0, 0), (1, 0), (2, 0), (3, 1)]]

    def test_rivers_with_one_name_stay_apart(self) -> None:
        """Two Dry Creeks that don't touch get two numbers and two watersheds."""
        one = reach(1, [(0, 0), (1, 0)], name="Dry Creek", basin="A")
        two = reach(2, [(5, 5), (6, 5)], name="Dry Creek", basin="B", path=2)
        names = fh.name_features(fh.join([one, two]), {"A": "Russian", "B": "Butte"})
        assert [fh.parts_of(n)[0]["basin"] for n in names] == ["Russian", "Butte"]

    def test_a_river_is_named_for_the_watershed_it_ends_in(self) -> None:
        """A side channel and a larger lower part belong to the same river."""
        upper = reach(1, [(0, 0), (1, 0)], name="Bear River", basin="A", sequence=9)
        lower = reach(2, [(1, 0), (2, 0)], name="Bear River", basin="B", order=5, sequence=3)
        side = reach(3, [(1, 0), (1.5, -1), (2, 0)], name="Bear River", path=8, sequence=5)
        (found,) = fh.name_features(fh.join([upper, lower, side]), {"A": "Upper", "B": "Lower"})
        assert found["properties"] == {
            "name": "Bear River",
            "basin": "Lower",
            "into": "",
            "bounds": [0, -1, 2, 0],
        }

    def test_a_creek_is_named_with_the_river_it_joins(self) -> None:
        """The way there goes along the main channel of a stream without a name."""
        creek = reach(1, [(0, 0), (1, 0)], name="Mill Creek", sequence=9)
        gap = reach(2, [(1, 0), (2, 0)], sequence=8)
        ditch = reach(3, [(2, 0), (2, 5)], order=2, sequence=6, name="Old Ditch", path=5)
        channel = reach(4, [(2, 0), (3, 0)], sequence=7)
        river = reach(5, [(3, 0), (4, 0)], name="Eel River", order=6, sequence=5)
        upstream = reach(6, [(1, 0), (1, 9)], name="Not Downstream", sequence=20, path=6)
        every = [creek, gap, ditch, channel, river, upstream]
        courses = fh.number_rivers(every)
        assert courses[1].into == "Eel River"
        assert courses[5].into == ""

    def test_larger_rivers_are_first_in_the_search_list(self) -> None:
        """The box shows the first matches among those with one name."""
        small = reach(1, [(0, 0), (1, 0)], name="Dry Creek", order=3)
        large = reach(2, [(5, 5), (6, 5)], name="Dry Creek", order=5, path=2)
        names = fh.name_features(fh.join([small, large]), {})
        assert [fh.parts_of(n)[0]["bounds"][0] for n in names] == [5, 0]

    def test_an_unnamed_stream_has_no_entry(self) -> None:
        """It is drawn and can't be searched for."""
        rivers = fh.join([reach(1, [(0, 0), (1, 0)])])
        assert fh.name_features(rivers, {}) == []
        assert fh.river_features(rivers)[0]["properties"] == {"order": 3}


class TestSimplify:
    """Lines lose points and keep their shape."""

    def test_a_straight_line_keeps_its_ends(self) -> None:
        """Points on the line are dropped."""
        assert fh.simplify([(0, 0), (1, 0), (2, 0), (3, 0)], 0.01) == [(0, 0), (3, 0)]

    def test_no_point_moves_more_than_the_tolerance(self) -> None:
        """Each dropped point is that close to the line that is left."""
        line = [(x / 50, math.sin(x / 7) / 10) for x in range(400)]
        kept = fh.simplify(line, 0.005)
        assert len(kept) < len(line) / 4
        assert (kept[0], kept[-1]) == (line[0], line[-1])
        for point in line:
            nearest = min(fh._offset(point, a, b) for a, b in pairwise(kept))
            assert nearest <= 0.005 + 1e-12

    def test_a_loop_keeps_its_far_side(self) -> None:
        """The ends of a loop are one point, which is no line to measure from."""
        loop = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]
        assert (1.0, 1.0) in fh.simplify(loop, 0.1)

    def test_a_point_past_an_end_is_measured_from_the_end(self) -> None:
        """A spur that doubles back lies on the line's extension."""
        spur = [(0.0, 0.0), (3.0, 0.0), (1.0, 0.0)]
        assert fh.simplify(spur, 0.1) == spur

    def test_one_point_is_an_error(self) -> None:
        """It can't be drawn."""
        with pytest.raises(ValueError, match="two points"):
            fh.simplify([(0, 0)], 1)


class TestDams:
    """The inventory's answers."""

    def test_dikes_are_left_out_and_the_largest_is_first(self) -> None:
        """A dike repeats the storage of its reservoir."""
        dike = dam("Folsom Dike 1", 1_120_000, IS_ASSOCIATED_STRUCTURE="Yes")
        built = fh.dam_features([dam("Pond", None), dike, dam("O`Shaughnessy", 360_000)])
        props: list[Any] = [d["properties"] for d in built]
        assert [p["name"] for p in props] == ["O'Shaughnessy", "Pond"]
        assert props[0]["river"] == "Cache Creek"
        assert props[1]["storage_af"] is None
        assert fh.parts_of(built[0])[1]["coordinates"] == [-122.12346, 38.76543]

    @pytest.mark.parametrize("name", ["Lake Camille (Deleted)", "Upper Lake Dam (breached)"])
    def test_a_dam_that_is_gone_is_left_out(self, name: str) -> None:
        """The inventory keeps its entry."""
        assert fh.dam_features([dam(name, 5)]) == []
        assert len(fh.dam_features([dam("Klau Dam (Blm)", 5)])) == 1

    def test_a_dam_without_a_name_is_an_error(self) -> None:
        """Its popup would be blank."""
        with pytest.raises(ValueError, match="no name"):
            fh.dam_features([dam(None, 5)])

    def test_a_cut_answer_is_an_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The inventory returns at most 2,000 dams and doesn't say so."""

        def serve(_url: str, params: dict[str, str]) -> dict[str, object]:
            return {"count": 3} if "returnCountOnly" in params else {"features": [dam("A", 1)]}

        monkeypatch.setattr(fh, "get_json", serve)
        with pytest.raises(ValueError, match="expected 3 dams, got 1"):
            fh.fetch_dams()


class Reply:
    """What `requests.get` returns."""

    def __init__(self, body: object, status: int = 200) -> None:
        """Hold a decoded body and a status."""
        self.body, self.status = body, status

    def raise_for_status(self) -> None:
        """Raise for an HTTP error, as requests does."""
        if self.status >= 400:
            raise fh.requests.HTTPError(str(self.status))

    def json(self) -> object:
        """Return the body."""
        return self.body


class TestRequests:
    """What counts as an answer."""

    def test_each_request_has_a_time_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A service that stops answering must not hang the script."""
        seen: dict[str, Any] = {}

        def get(_url: str, **kwargs: Any) -> Reply:
            seen.update(kwargs)
            return Reply({"ok": 1})

        monkeypatch.setattr(fh.requests, "get", get)
        assert fh.get_json("u", {"a": "b"}) == {"ok": 1}
        assert seen == {"params": {"a": "b"}, "timeout": fh.REQUEST_TIMEOUT_S}

    @pytest.mark.parametrize(
        "reply", [Reply({"error": {"code": 400}}), Reply([1]), Reply({"features": []}, 503)]
    )
    def test_an_error_is_not_data(self, monkeypatch: pytest.MonkeyPatch, reply: Reply) -> None:
        """ArcGIS reports an error with HTTP 200."""
        monkeypatch.setattr(fh.requests, "get", lambda _url, **_kwargs: reply)
        with pytest.raises((ValueError, fh.requests.HTTPError)):
            _ = fh.get_json("u", {})

    def test_an_absurd_count_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """It would mean hours of requests."""
        monkeypatch.setattr(fh, "get_json", lambda _u, _p: {"numberMatched": 200_001})
        with pytest.raises(ValueError, match="200001 reaches"):
            _ = fh.fetch_reaches("x")

    def test_a_gauge_on_a_small_creek_brings_its_whole_creek(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Only river gauges count, and their reaches are asked for by number."""
        sites = tmp_path / "sites.csv"
        _ = sites.write_text("COMID,Kind\n1,river\n2,canal\n9,river\n")
        line = [(0.0, 0.0), (1.0, 1.0)]
        asked: list[str] = []

        def fetch(condition: str) -> list[fh.Reach]:
            asked.append(condition)
            if "comid" in condition:
                return [reach(9, line, order=1, path=90)]
            return [
                reach(1, line, order=2, path=10), reach(3, line, order=2, path=10),
                reach(2, line, order=2, path=20),
            ]  # fmt: skip

        monkeypatch.setattr(fh, "GAUGE_LIST", sites)
        monkeypatch.setattr(fh, "fetch_reaches", fetch)
        assert sorted(r.comid for r in fh.fetch_rivers()) == [1, 3, 9]
        assert asked == ["streamorde >= 2", "comid IN (9)"]


def test_a_cut_list_of_watersheds_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rivers would lose their watershed, and the lakes whole downloads."""
    sheds = [{"properties": {"huc8": f"1805000{n}", "name": f"Basin {n}"}} for n in range(3)]
    answer: dict[str, object] = {"features": sheds, "numberMatched": 3}
    monkeypatch.setattr(fh, "get_json", lambda _url, _params: answer)
    assert fh.watershed_names()["18050002"] == "Basin 2"
    answer["numberMatched"] = 87
    with pytest.raises(ValueError, match="expected 87 watersheds, got 3"):
        _ = fh.watershed_names()
    answer.update(features=[], numberMatched=0)
    with pytest.raises(ValueError, match="got 0"):
        _ = fh.watershed_names()


@pytest.mark.parametrize("number", [math.nan, math.inf])
def test_a_number_json_lacks_is_not_written(tmp_path: Path, number: float) -> None:
    """The browser would refuse the whole file."""
    with pytest.raises(ValueError, match="JSON"):
        fh.write_collection([{"acres": number}], tmp_path / "lakes.json")
    assert not list(tmp_path.iterdir())


def test_an_empty_or_huge_file_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file on the map stays as it was."""
    path = tmp_path / "rivers.json"
    with pytest.raises(ValueError, match="0 features"):
        fh.write_collection([], path)
    monkeypatch.setattr(fh, "MAX_RAW_BYTES", 10)
    with pytest.raises(ValueError, match="1 features"):
        fh.write_collection([{"type": "Feature"}], path)
    assert not path.exists()


RIVER_FILES = ["river-names-norcal.json", "rivers-norcal.json"]


@pytest.mark.parametrize(
    ("argv", "written"),
    [
        ([], ["dams-norcal.json", "lakes-norcal.json", *RIVER_FILES]),
        (["dams"], ["dams-norcal.json"]),
        (["lakes"], ["lakes-norcal.json"]),
        (["rivers"], RIVER_FILES),
    ],
)
def test_one_kind_can_be_rebuilt_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str], written: list[str]
) -> None:
    """The rivers take minutes and the others don't."""
    asked: list[object] = []

    def lakes(*args: object) -> list[dict[str, object]]:
        asked.append(args)
        return [{"type": "Feature"}]

    creek = reach(1, [(0.0, 0.0), (1.0, 1.0)], name="Dry Creek")
    monkeypatch.setattr(fh, "fetch_dams", lambda: [dam("A", 1)])
    monkeypatch.setattr(fh, "fetch_rivers", lambda: [creek])
    monkeypatch.setattr(fh, "fetch_lakes", lakes)
    basins = {"18050004": "San Francisco Bay", "18050001": "Suisun Bay", "16050101": "Lake Tahoe"}
    monkeypatch.setattr(fh, "watershed_names", lambda: basins)
    assert fh.main([*argv, "--out", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == written
    if "lakes-norcal.json" in written:
        assert asked == [(("CA", "NV"), ["1605", "1805"], fh.REGION_BOUNDS)]


class TestShippedFiles:
    """The files in the repository."""

    @staticmethod
    def read(name: str) -> list[dict[str, Any]]:
        """Read one of the map's files."""
        raw = (DATA / name).read_bytes()
        assert len(raw) <= fh.MAX_RAW_BYTES
        features: list[dict[str, Any]] = json.loads(raw)["features"]
        return features

    def test_each_river_gauge_is_near_a_line(self) -> None:
        """Nearly all are within 300 m, as the gauge list gives positions by hand."""
        cells: dict[tuple[int, int], list[fh.Point]] = {}
        for river in self.read("rivers-norcal.json"):
            for line in river["geometry"]["coordinates"]:
                for (x0, y0), (x1, y1) in pairwise(line):
                    steps = max(1, math.ceil(math.hypot(x1 - x0, y1 - y0) / 0.001))
                    for i in range(steps + 1):
                        x, y = x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps
                        cells.setdefault((int(x * 100), int(y * 100)), []).append((x, y))
        with fh.GAUGE_LIST.open(newline="", encoding="utf-8") as handle:
            gauges = [
                (float(r["LonSite"]), float(r["LatSite"]))
                for r in csv.DictReader(handle)
                if r["Kind"] == "river"
            ]
        near = 0
        for x, y in gauges:
            around = [
                p
                for dx in (-1, 0, 1)
                for dy in (-1, 0, 1)
                for p in cells.get((int(x * 100) + dx, int(y * 100) + dy), [])
            ]
            near += any(math.hypot((px - x) * 0.79, py - y) < 0.0027 for px, py in around)
        assert near >= 0.95 * len(gauges), f"{near} of {len(gauges)}"

    def test_the_searchable_rivers_are_drawn(self) -> None:
        """The two river files are from one run."""
        drawn = {f["properties"].get("name") for f in self.read("rivers-norcal.json")}
        named = self.read("river-names-norcal.json")
        assert {f["properties"]["name"] for f in named} == drawn - {None}
        assert all(f["properties"]["basin"] for f in named)
        for name in (
            "Sacramento River", "Russian River", "Napa River", "Guadalupe River", "American River",
        ):  # fmt: skip
            assert name in drawn

    def test_few_rivers_read_the_same_in_the_search_box(self) -> None:
        """54 of 3,632 had another with the same name, watershed, and river below."""
        seen: dict[tuple[str, ...], int] = {}
        for river in self.read("river-names-norcal.json"):
            key = tuple(river["properties"][k] for k in ("name", "basin", "into"))
            seen[key] = seen.get(key, 0) + 1
        assert sum(n for n in seen.values() if n > 1) <= 60

    def test_the_lines_keep_their_shape(self) -> None:
        """The Russian River is 177 km long, and a rough outline would be shorter."""
        length = 0.0
        for river in self.read("rivers-norcal.json"):
            if river["properties"].get("name") == "Russian River":
                for line in river["geometry"]["coordinates"]:
                    length += sum(
                        math.hypot((x1 - x0) * 86.7, (y1 - y0) * 111.1)
                        for (x0, y0), (x1, y1) in pairwise(line)
                    )
        assert 160 < length < 200

    def test_the_largest_reservoirs_are_there(self) -> None:
        """These were the whole list before, apart from the smaller ones."""
        dams = {f["properties"]["name"] for f in self.read("dams-norcal.json")}
        for name in ("Shasta Dam", "Trinity Dam", "Oroville Dam", "Folsom Dam", "Monticello Dam"):
            assert name in dams
