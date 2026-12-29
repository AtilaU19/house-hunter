"""Pure geometry helpers for layers read from GeoPackage files.

Reads GeoPackage binary blobs and their WKB payload (ISO and EWKB, both byte
orders, Z/M values dropped), decides which polygon contains a point, and
measures the distance in meters from a point to a polygon.

Coordinates inside geometries are (x, y) = (lon, lat) in WGS 84 (EPSG:4326).
The public point functions take (lat, lon) explicitly. Standard library only.
"""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable, Iterator

Point = tuple[float, float]
Edge = tuple[Point, Point]
Ring = list[Point]
Polygon = list[Ring]
MultiPolygon = list[Polygon]

# Mean Earth radius (meters), kept for callers that want a sphere.
EARTH_RADIUS_M = 6371008.8
_M_PER_DEGREE = EARTH_RADIUS_M * math.pi / 180.0
# WGS 84 / GRS 80 ellipsoid: local scales are within a few parts per million
# of the true geodesic distance for the few kilometers measured here.
_A = 6378137.0
_E2 = 0.00669438002290


def meters_per_degree(lat: float) -> tuple[float, float]:
    """(meters per degree of latitude, meters per degree of longitude) at a
    latitude, on the ellipsoid (meridian and prime vertical radii)."""
    s = math.sin(math.radians(lat))
    w = math.sqrt(1.0 - _E2 * s * s)
    meridian = _A * (1.0 - _E2) / (w * w * w)
    prime_vertical = _A / w
    return (
        meridian * math.pi / 180.0,
        prime_vertical * math.cos(math.radians(lat)) * math.pi / 180.0,
    )


# Tolerance, in degrees, for "exactly on an edge" (about 0.1 micrometer).
EDGE_EPS = 1e-12

_KIND_BY_BASE = {
    1: "Point",
    2: "LineString",
    3: "Polygon",
    4: "MultiPoint",
    5: "MultiLineString",
    6: "MultiPolygon",
    7: "GeometryCollection",
}
_MULTI_CHILD_KIND = {
    "MultiPoint": "Point",
    "MultiLineString": "LineString",
    "MultiPolygon": "Polygon",
}

_EWKB_Z = 0x80000000
_EWKB_M = 0x40000000
_EWKB_SRID = 0x20000000
_EWKB_TYPE_MASK = 0x0FFFFFFF

# GeoPackage envelope indicator -> envelope size in bytes (codes 5-7 are invalid).
_ENVELOPE_SIZE = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}


class GeometryError(ValueError):
    """Malformed, truncated or unsupported geometry data."""


class _Reader:
    __slots__ = ("data", "pos")

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        end = self.pos + n
        if n < 0 or end > len(self.data):
            raise GeometryError("truncated geometry data")
        chunk = self.data[self.pos : end]
        self.pos = end
        return chunk

    def unpack_one(self, fmt: str) -> int:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def need(self, count: int, item_size: int) -> None:
        """Refuse a declared count of items that the remaining bytes cannot hold."""
        if count < 0 or count * item_size > len(self.data) - self.pos:
            raise GeometryError(f"declared count {count} is larger than the remaining data")


# Deepest GeometryCollection nesting accepted (the top-level geometry is level 0).
_MAX_NESTING = 32


def _read_coords(rd: _Reader, endian: str, count: int, ncoord: int) -> list[Point]:
    """Read count points of ncoord doubles each, keeping only x and y."""
    rd.need(count, 8 * ncoord)
    buf = rd.take(8 * ncoord * count)
    vals = struct.unpack(f"{endian}{ncoord * count}d", buf)
    points = list(zip(vals[0::ncoord], vals[1::ncoord], strict=True))
    if not all(math.isfinite(x) and math.isfinite(y) for x, y in points):
        raise GeometryError("geometry has a non-finite (NaN or infinite) coordinate")
    return points


def _read_count(rd: _Reader, endian: str) -> int:
    return rd.unpack_one(endian + "I")


def _read_ring(rd: _Reader, endian: str, ncoord: int) -> Ring:
    return _read_coords(rd, endian, _read_count(rd, endian), ncoord)


def _read_geometry(rd: _Reader, depth: int = 0) -> tuple[str, object]:
    if depth > _MAX_NESTING:
        raise GeometryError(f"geometry nested more than {_MAX_NESTING} levels deep")
    order = rd.take(1)[0]
    if order == 1:
        endian = "<"
    elif order == 0:
        endian = ">"
    else:
        raise GeometryError(f"unknown byte order flag {order}")

    code = rd.unpack_one(endian + "I")
    has_z = has_m = has_srid = False
    if code & 0xE0000000:
        # EWKB (PostGIS style): dimension and SRID are flags on the type code.
        has_z = bool(code & _EWKB_Z)
        has_m = bool(code & _EWKB_M)
        has_srid = bool(code & _EWKB_SRID)
        base = code & _EWKB_TYPE_MASK
    else:
        # ISO WKB: 1000 = Z, 2000 = M, 3000 = ZM.
        dim, base = divmod(code, 1000)
        if dim > 3:
            raise GeometryError(f"unknown geometry type code {code}")
        has_z = dim in (1, 3)
        has_m = dim in (2, 3)

    if base not in _KIND_BY_BASE:
        raise GeometryError(f"unknown geometry type code {code}")
    kind = _KIND_BY_BASE[base]

    if has_srid:
        rd.unpack_one(endian + "i")
    ncoord = 2 + int(has_z) + int(has_m)

    if kind == "Point":
        return kind, _read_coords(rd, endian, 1, ncoord)[0]
    if kind == "LineString":
        return kind, _read_coords(rd, endian, _read_count(rd, endian), ncoord)
    if kind == "Polygon":
        nrings = _read_count(rd, endian)
        rd.need(nrings, 4)  # every ring has at least its point count
        return kind, [_read_ring(rd, endian, ncoord) for _ in range(nrings)]

    nparts = _read_count(rd, endian)
    rd.need(nparts, 5)  # every part has at least a byte order flag and a type code
    if kind == "GeometryCollection":
        return kind, [_read_geometry(rd, depth + 1) for _ in range(nparts)]

    expected = _MULTI_CHILD_KIND[kind]
    parts = []
    for _ in range(nparts):
        child_kind, child = _read_geometry(rd, depth + 1)
        if child_kind != expected:
            raise GeometryError(f"{kind} contains a {child_kind}, expected {expected}")
        parts.append(child)
    return kind, parts


def parse_wkb(data: bytes) -> tuple[str, object]:
    """Parse one WKB (or EWKB) geometry into (kind, coords).

    coords: Point -> (x, y); LineString/MultiPoint -> list of (x, y);
    Polygon -> list of rings; MultiLineString -> list of lines;
    MultiPolygon -> list of polygons; GeometryCollection -> list of (kind, coords).
    Z and M values are dropped. Raises GeometryError on truncated, unknown or
    trailing data.
    """
    rd = _Reader(bytes(data))
    result = _read_geometry(rd)
    if rd.pos != len(rd.data):
        raise GeometryError("trailing bytes after geometry")
    return result


def gpkg_srs_id(blob: bytes) -> int:
    """The srs_id in a GeoPackage geometry header (bytes 4-7, in the byte order of the flags)."""
    data = bytes(blob)
    if len(data) < 8:
        raise GeometryError("GeoPackage header truncated")
    if data[:2] != b"GP":
        raise GeometryError("bad GeoPackage magic")
    endian = "<" if data[3] & 0x01 else ">"
    (srs_id,) = struct.unpack_from(endian + "i", data, 4)
    return srs_id


def parse_gpkg_geometry(blob: bytes) -> tuple[str, object] | None:
    """Parse a GeoPackage geometry blob. Returns None for an empty geometry."""
    data = bytes(blob)
    if len(data) < 8:
        raise GeometryError("GeoPackage header truncated")
    if data[:2] != b"GP":
        raise GeometryError("bad GeoPackage magic")
    flags = data[3]
    if flags & 0x20:
        raise GeometryError("extended GeoPackage geometry is not supported")
    envelope_code = (flags >> 1) & 0x07
    if envelope_code not in _ENVELOPE_SIZE:
        raise GeometryError(f"invalid envelope indicator {envelope_code}")
    # Bytes 4-7 are the srs_id; it is not needed here.
    offset = 8 + _ENVELOPE_SIZE[envelope_code]
    if len(data) < offset:
        raise GeometryError("GeoPackage envelope truncated")
    if flags & 0x10:
        return None
    return parse_wkb(data[offset:])


def as_multipolygon(kind: str, coords: object) -> MultiPolygon | None:
    """Areal geometry as a MultiPolygon; None for non-areal kinds.

    For a GeometryCollection, returns its areal parts (possibly an empty list).
    """
    if kind == "Polygon":
        return [coords]  # type: ignore[list-item]
    if kind == "MultiPolygon":
        return coords  # type: ignore[return-value]
    if kind == "GeometryCollection":
        parts: MultiPolygon = []
        for sub_kind, sub_coords in coords:  # type: ignore[union-attr]
            sub = as_multipolygon(sub_kind, sub_coords)
            if sub:
                parts.extend(sub)
        return parts
    return None


def _on_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> bool:
    dx = bx - ax
    dy = by - ay
    length = math.hypot(dx, dy)
    if length == 0.0:
        return px == ax and py == ay
    # Perpendicular distance from the point to the segment's line, in degrees.
    if abs(dx * (py - ay) - dy * (px - ax)) > EDGE_EPS * length:
        return False
    return (
        min(ax, bx) - EDGE_EPS <= px <= max(ax, bx) + EDGE_EPS
        and min(ay, by) - EDGE_EPS <= py <= max(ay, by) + EDGE_EPS
    )


def ring_edges(ring: Ring) -> Iterator[Edge]:
    """Every edge of a ring, which closes itself if it is not closed."""
    return zip(ring, ring[1:] + ring[:1], strict=True)


def place_among_edges(px: float, py: float, edges: Iterable[Edge]) -> tuple[bool, bool]:
    """(on an edge, inside by the even-odd rule) for the edges of one ring. An edge
    entirely above or below the point can neither hold it nor be crossed by the ray:
    it is skipped here, and may as well be left out by the caller."""
    low, high = py - EDGE_EPS, py + EDGE_EPS
    inside = False
    for (ax, ay), (bx, by) in edges:
        if (ay > high and by > high) or (ay < low and by < low):
            continue
        if _on_segment(px, py, ax, ay, bx, by):
            return True, False
        if (ay > py) != (by > py) and px < (bx - ax) * (py - ay) / (by - ay) + ax:
            inside = not inside
    return False, inside


def _polygon_contains(px: float, py: float, polygon: Polygon) -> bool:
    if not polygon or not polygon[0]:
        return False
    places = [place_among_edges(px, py, ring_edges(ring)) for ring in polygon]
    if any(on_edge for on_edge, _ in places):
        return True
    return places[0][1] and not any(inside for _, inside in places[1:])


def point_in_multipolygon(lat: float, lon: float, mp: MultiPolygon) -> bool:
    """True when the point is inside any polygon (inside exterior, outside holes).

    Points exactly on a ring edge count as inside.
    """
    px, py = lon, lat
    return any(_polygon_contains(px, py, polygon) for polygon in mp)


def _distance_origin_to_segment(ax: float, ay: float, bx: float, by: float) -> float:
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(ax, ay)
    t = -(ax * dx + ay * dy) / length_sq
    t = min(1.0, max(0.0, t))
    return math.hypot(ax + t * dx, ay + t * dy)


def distance_to_multipolygon_m(lat: float, lon: float, mp: MultiPolygon) -> float:
    """Distance in meters from the point to the geometry; 0.0 when inside.

    Uses a local projection centered on the point with the ellipsoid's scales
    at that latitude, and the distance to each ring edge in that plane (well
    under 0.1 % off for distances of a few kilometers). Returns inf for an
    empty geometry. ``layers.LayerIndex`` gives the same answer for a whole layer
    without going through every edge.
    """
    if point_in_multipolygon(lat, lon, mp):
        return 0.0
    per_lat, per_lon = meters_per_degree(lat)
    best = math.inf
    for polygon in mp:
        for ring in polygon:
            pts = [((x - lon) * per_lon, (y - lat) * per_lat) for x, y in ring]
            # Each vertex with its predecessor: every edge, including the closing one.
            for (ax, ay), (bx, by) in zip(pts[-1:] + pts[:-1], pts, strict=True):
                d = _distance_origin_to_segment(ax, ay, bx, by)
                if d < best:
                    best = d
    return best


def bbox(mp: MultiPolygon) -> tuple[float, float, float, float]:
    """(min_lat, min_lon, max_lat, max_lon) of all vertices."""
    xs: list[float] = []
    ys: list[float] = []
    for polygon in mp:
        for ring in polygon:
            for x, y in ring:
                xs.append(x)
                ys.append(y)
    if not xs:
        raise GeometryError("empty geometry has no bounding box")
    return min(ys), min(xs), max(ys), max(xs)


def distance_lower_bound_m(lat: float, lon: float, box: tuple[float, float, float, float]) -> float:
    """Lower bound, in meters, of the distance from the point to anything in the box.

    Uses the same projection as distance_to_multipolygon_m, so it never exceeds
    the true distance to a geometry whose vertices lie in the box. 0.0 inside.
    """
    min_lat, min_lon, max_lat, max_lon = box
    gap_lat = max(min_lat - lat, 0.0, lat - max_lat)
    gap_lon = max(min_lon - lon, 0.0, lon - max_lon)
    per_lat, per_lon = meters_per_degree(lat)
    dy = gap_lat * per_lat
    dx = gap_lon * per_lon
    # Small safety factor against floating-point rounding.
    return math.hypot(dx, dy) * (1.0 - 1e-9)
