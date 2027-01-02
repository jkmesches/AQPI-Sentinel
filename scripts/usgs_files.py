"""Read the shapefiles the USGS publishes, without downloading whole archives.

An archive of one large watershed is up to 270 MB, and the water bodies are
under a tenth of it. A ZIP file can be read in pieces, so `RangeFile` asks the
server for the needed pieces only.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

import requests
from typing_extensions import override

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

REQUEST_TIMEOUT_S = 120

SHAPEFILE_CODE = 9994
SHAPE_HEADER_BYTES = 100
FILE_WORDS_AT = 24  # the file's length in 16-bit words
RECORD_HEADER_BYTES = 8
NULL_SHAPE = 0
# Polygon, PolygonZ, and PolygonM, which start with the same fields.
POLYGON_SHAPES = frozenset({5, 15, 25})
# The shape type, the bounds, and the counts of rings and points.
POLYGON_HEAD = struct.Struct("<i4d2i")

# The counts of rows, header bytes, and bytes per row.
TABLE_HEAD = struct.Struct("<IHH")
TABLE_HEAD_AT = 4
FIELD_BYTES = 32
FIELD_NAME_BYTES = 11
FIELD_WIDTH_AT = 16
TABLE_ENCODING = "cp1252"  # as the language byte of the USGS tables says

# How many parallels to try for the widest stretch of water.
PARALLELS = 24

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]
Ring = Sequence[Point]


class RangeFile(io.RawIOBase):
    """A file on a web server, read in pieces."""

    def __init__(self, url: str) -> None:
        """Ask how long the file is.

        Args:
            url: The file.

        Raises:
            requests.RequestException: If the request fails.
            ValueError: If the server doesn't say how long it is.
        """
        super().__init__()
        self._url = url
        self._session = requests.Session()
        reply = self._session.head(url, timeout=REQUEST_TIMEOUT_S, allow_redirects=True)
        reply.raise_for_status()
        length = reply.headers.get("Content-Length", "")
        if not length.isdigit():
            raise ValueError(f"{url} has no length")
        self._length = int(length)
        self._at = 0

    @override
    def readable(self) -> bool:
        """Tell that the file can be read."""
        return True

    @override
    def seekable(self) -> bool:
        """Tell that the file can be read from any position."""
        return True

    @override
    def tell(self) -> int:
        """Return the position of the next byte."""
        return self._at

    @override
    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        """Move to a position, which costs no request.

        Args:
            offset: Bytes from where `whence` says.
            whence: The start, the current position, or the end.

        Returns:
            The new position from the start.

        Raises:
            ValueError: If the position is before the start.
        """
        origin = {io.SEEK_SET: 0, io.SEEK_CUR: self._at, io.SEEK_END: self._length}[whence]
        if origin + offset < 0:
            raise ValueError(f"position {origin + offset} is before the start")
        self._at = origin + offset
        return self._at

    @override
    def readinto(self, buffer: WriteableBuffer) -> int:
        """Fetch as many bytes as fit in a buffer.

        Args:
            buffer: Where to put them.

        Returns:
            How many were read, which is 0 at the end.

        Raises:
            requests.RequestException: If the request fails.
            ValueError: If the server sends something other than the piece asked for.
        """
        view = memoryview(buffer).cast("B")
        last = min(self._at + len(view), self._length) - 1
        if last < self._at:
            return 0
        reply = self._session.get(
            self._url,
            headers={"Range": f"bytes={self._at}-{last}"},
            timeout=REQUEST_TIMEOUT_S,
        )
        reply.raise_for_status()
        piece = reply.content
        if len(piece) != last - self._at + 1:
            raise ValueError(f"{self._url} sent {len(piece)} bytes for {self._at}-{last}")
        view[: len(piece)] = piece
        self._at += len(piece)
        return len(piece)

    @override
    def close(self) -> None:
        """Close the connection."""
        self._session.close()
        super().close()


@dataclass(frozen=True)
class Outline:
    """A polygon of a shapefile, whose points are decoded when asked for."""

    bounds: Bounds
    """West, south, east, and north."""
    content: bytes
    """The record as the file has it."""

    def rings(self) -> list[Ring]:
        """Decode the outer edges and the islands.

        Returns:
            The rings, each closed.
        """
        *_, ring_count, point_count = POLYGON_HEAD.unpack_from(self.content)
        points_at = POLYGON_HEAD.size + 4 * ring_count
        starts = struct.unpack_from(f"<{ring_count}i", self.content, POLYGON_HEAD.size)
        raw = self.content[points_at : points_at + 16 * point_count]
        points: list[Point] = list(struct.iter_unpack("<2d", raw))
        ends = (*starts[1:], point_count)
        return [points[a:b] for a, b in zip(starts, ends, strict=True)]

    def contains(self, at: Point) -> bool:
        """Tell whether a point is inside and not on an island.

        Args:
            at: Longitude and latitude.

        Returns:
            True when it is inside.
        """
        west, south, east, north = self.bounds
        if not (west <= at[0] <= east and south <= at[1] <= north):
            return False
        return sum(x > at[0] for x in crossings(self.rings(), at[1])) % 2 == 1

    def middle(self) -> Point:
        """Choose a point inside, off the islands and away from the edge.

        The middle of the bounds can be on land, as in a curved reservoir.

        Returns:
            The middle of the widest stretch from west to east.

        Raises:
            ValueError: If the outline has no area.
        """
        rings = self.rings()
        _, south, _, north = self.bounds
        best: tuple[float, Point] = (0.0, (0.0, 0.0))
        for i in range(PARALLELS):
            latitude = south + (north - south) * (i + 0.5) / PARALLELS
            edges = crossings(rings, latitude)
            for west, east in zip(edges[::2], edges[1::2], strict=True):
                best = max(best, (east - west, ((west + east) / 2, latitude)))
        if best[0] == 0:
            raise ValueError("the outline has no area")
        return best[1]


def crossings(rings: Sequence[Ring], latitude: float) -> list[float]:
    """Find where a parallel crosses an outline.

    Args:
        rings: The outline, with its islands.
        latitude: The parallel, in degrees.

    Returns:
        The longitudes from west to east. The inside is between the first and
        the second, between the third and the fourth, and so on.
    """
    found: list[float] = []
    for ring in rings:
        for (x0, y0), (x1, y1) in pairwise(ring):
            if (y0 > latitude) != (y1 > latitude):
                found.append(x0 + (latitude - y0) * (x1 - x0) / (y1 - y0))
    return sorted(found)


def read_outlines(raw: bytes) -> Iterator[Outline | None]:
    """Read the polygons of a .shp file.

    Args:
        raw: The file.

    Yields:
        One polygon per row of the .dbf file, or None for a row without a shape.

    Raises:
        ValueError: If the file isn't a shapefile of polygons or was cut short.
    """
    if len(raw) < SHAPE_HEADER_BYTES or struct.unpack_from(">i", raw)[0] != SHAPEFILE_CODE:
        raise ValueError("not a shapefile")
    if 2 * struct.unpack_from(">i", raw, FILE_WORDS_AT)[0] != len(raw):
        raise ValueError("the shapefile was cut short")
    at = SHAPE_HEADER_BYTES
    while at < len(raw):
        # The record's number, and its length in 16-bit words.
        head = raw[at : at + RECORD_HEADER_BYTES]
        size = 2 * struct.unpack(">2i", head)[1] if len(head) == RECORD_HEADER_BYTES else 0
        content = raw[at + RECORD_HEADER_BYTES : at + RECORD_HEADER_BYTES + size]
        if size < 4 or len(content) != size:
            raise ValueError("the shapefile was cut short")
        at += RECORD_HEADER_BYTES + size
        (kind,) = struct.unpack_from("<i", content)
        if kind == NULL_SHAPE:
            yield None
        elif kind in POLYGON_SHAPES:
            _, west, south, east, north, _, _ = POLYGON_HEAD.unpack_from(content)
            yield Outline((west, south, east, north), content)
        else:
            raise ValueError(f"shape type {kind} is not a polygon")


def read_table(raw: bytes) -> list[dict[str, str]]:
    """Read the rows of a .dbf file.

    Args:
        raw: The file.

    Returns:
        One dictionary per row, with lower-case names and the values as text.

    Raises:
        ValueError: If the file was cut short or isn't in the USGS's encoding.
    """
    if len(raw) < FIELD_BYTES:
        raise ValueError("the table was cut short")
    count, head_bytes, row_bytes = TABLE_HEAD.unpack_from(raw, TABLE_HEAD_AT)
    if len(raw) < head_bytes + count * row_bytes:
        raise ValueError("the table was cut short")
    fields: list[tuple[str, int, int]] = []
    column = 1  # past the deletion mark
    # One more byte ends the header.
    for at in range(FIELD_BYTES, head_bytes - 1, FIELD_BYTES):
        name = raw[at : at + FIELD_NAME_BYTES].split(b"\0")[0].decode("ascii").lower()
        width = raw[at + FIELD_WIDTH_AT]
        fields.append((name, column, column + width))
        column += width
    return [
        {
            name: raw[row + a : row + b].decode(TABLE_ENCODING).strip()
            for name, a, b in fields
        }
        for row in range(head_bytes, head_bytes + count * row_bytes, row_bytes)
    ]
