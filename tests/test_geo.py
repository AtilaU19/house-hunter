from __future__ import annotations

import math
import random
import struct

import pytest

from househunter.geo import (
    GeometryError,
    as_multipolygon,
    bbox,
    distance_lower_bound_m,
    distance_to_multipolygon_m,
    gpkg_srs_id,
    parse_gpkg_geometry,
    parse_wkb,
    point_in_multipolygon,
)

# Invented coordinates, near lat -30, lon -51. Points are (x=lon, y=lat).
LAT0, LAT1 = -30.0, -29.99
LON0, LON1 = -51.0, -50.99
SQUARE = [[[(LON0, LAT0), (LON1, LAT0), (LON1, LAT1), (LON0, LAT1), (LON0, LAT0)]]]


def _order(endian: str) -> bytes:
    return b"\x01" if endian == "<" else b"\x00"


def _header(endian, base, dim=0, *, ewkb=False, srid=None):
    z = dim in (1, 3)
    m = dim in (2, 3)
    if ewkb:
        code = base
        code |= 0x80000000 if z else 0
        code |= 0x40000000 if m else 0
        code |= 0x20000000 if srid is not None else 0
    else:
        code = base + 1000 * dim
    out = _order(endian) + struct.pack(endian + "I", code)
    if ewkb and srid is not None:
        out += struct.pack(endian + "i", srid)
    return out


def _pts(endian, pts, dim=0):
    out = b""
    for x, y in pts:
        vals = [x, y]
        if dim in (1, 3):
            vals.append(99.5)  # Z, must be dropped
        if dim in (2, 3):
            vals.append(7.25)  # M, must be dropped
        out += struct.pack(endian + "d" * len(vals), *vals)
    return out


def point_wkb(xy, endian="<", dim=0, **kw):
    return _header(endian, 1, dim, **kw) + _pts(endian, [xy], dim)


def line_wkb(pts, endian="<", dim=0, **kw):
    return (
        _header(endian, 2, dim, **kw) + struct.pack(endian + "I", len(pts)) + _pts(endian, pts, dim)
    )


def polygon_wkb(rings, endian="<", dim=0, **kw):
    out = _header(endian, 3, dim, **kw) + struct.pack(endian + "I", len(rings))
    for ring in rings:
        out += struct.pack(endian + "I", len(ring)) + _pts(endian, ring, dim)
    return out


def multi_wkb(base, children, endian="<", dim=0, **kw):
    return (
        _header(endian, base, dim, **kw)
        + struct.pack(endian + "I", len(children))
        + b"".join(children)
    )


def gpkg_blob(wkb, *, env_code=0, little=True, empty=False, magic=b"GP", extended=False):
    e = "<" if little else ">"
    flags = (0x01 if little else 0) | (env_code << 1)
    flags |= 0x10 if empty else 0
    flags |= 0x20 if extended else 0
    env_len = {0: 0, 1: 4, 2: 6, 3: 6, 4: 8}.get(env_code, 0)
    env = struct.pack(
        e + "d" * env_len, *[-51.0, -50.99, -30.0, -29.99, 0.0, 0.0, 0.0, 0.0][:env_len]
    )
    return magic + bytes([0, flags]) + struct.pack(e + "i", 4326) + env + wkb


SQUARE_RING = [(-51.0, -30.0), (-50.99, -30.0), (-50.99, -29.99), (-51.0, -29.99)]
HOLE_RING = [(-50.996, -29.996), (-50.994, -29.996), (-50.994, -29.994), (-50.996, -29.994)]


# --- WKB -------------------------------------------------------------------


@pytest.mark.parametrize("endian", ["<", ">"])
def test_point_both_endians(endian):
    assert parse_wkb(point_wkb((-51.2, -30.03), endian)) == ("Point", (-51.2, -30.03))


@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("dim", [0, 1, 2, 3])
def test_iso_z_m_variants_drop_extra_values(endian, dim):
    blob = polygon_wkb([SQUARE_RING], endian=endian, dim=dim)
    assert parse_wkb(blob) == ("Polygon", [SQUARE_RING])
    line = line_wkb([(-51.0, -30.0), (-50.5, -29.5)], endian=endian, dim=dim)
    assert parse_wkb(line) == ("LineString", [(-51.0, -30.0), (-50.5, -29.5)])


@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("dim", [0, 1, 2, 3])
def test_ewkb_with_srid_and_flags(endian, dim):
    blob = point_wkb((-51.1, -30.1), endian, dim, ewkb=True, srid=4674)
    assert parse_wkb(blob) == ("Point", (-51.1, -30.1))
    blob = polygon_wkb([SQUARE_RING], endian, dim, ewkb=True, srid=4326)
    assert parse_wkb(blob) == ("Polygon", [SQUARE_RING])


def test_ewkb_without_srid():
    blob = point_wkb((-51.1, -30.1), ">", 1, ewkb=True)
    assert parse_wkb(blob) == ("Point", (-51.1, -30.1))


def test_polygon_with_hole_keeps_rings_in_order():
    blob = polygon_wkb([SQUARE_RING, HOLE_RING])
    assert parse_wkb(blob) == ("Polygon", [SQUARE_RING, HOLE_RING])


def test_multi_and_collection_kinds():
    mp = multi_wkb(6, [polygon_wkb([SQUARE_RING]), polygon_wkb([HOLE_RING])], dim=1)
    assert parse_wkb(mp) == ("MultiPolygon", [[SQUARE_RING], [HOLE_RING]])
    mpt = multi_wkb(4, [point_wkb((1.0, 2.0)), point_wkb((3.0, 4.0), ">")], endian=">")
    assert parse_wkb(mpt) == ("MultiPoint", [(1.0, 2.0), (3.0, 4.0)])
    mls = multi_wkb(5, [line_wkb([(0.0, 0.0), (1.0, 1.0)])])
    assert parse_wkb(mls) == ("MultiLineString", [[(0.0, 0.0), (1.0, 1.0)]])
    gc = multi_wkb(7, [point_wkb((5.0, 6.0)), polygon_wkb([SQUARE_RING])])
    assert parse_wkb(gc) == (
        "GeometryCollection",
        [("Point", (5.0, 6.0)), ("Polygon", [SQUARE_RING])],
    )


def test_wkb_truncated_everywhere_raises():
    blob = polygon_wkb([SQUARE_RING, HOLE_RING], dim=3)
    for cut in range(len(blob)):
        with pytest.raises(GeometryError):
            parse_wkb(blob[:cut])


def test_wkb_unknown_type_byte_order_and_trailing_bytes_raise():
    with pytest.raises(GeometryError):
        parse_wkb(_order("<") + struct.pack("<I", 9999))
    with pytest.raises(GeometryError):
        parse_wkb(_order("<") + struct.pack("<I", 4001))  # Z code with unknown base
    with pytest.raises(GeometryError):
        parse_wkb(b"\x02" + struct.pack("<I", 1) + struct.pack("<dd", 0.0, 0.0))
    with pytest.raises(GeometryError):
        parse_wkb(point_wkb((1.0, 2.0)) + b"\x00")
    with pytest.raises(GeometryError):
        parse_wkb(multi_wkb(6, [point_wkb((1.0, 2.0))]))  # MultiPolygon with a Point


# --- GeoPackage ------------------------------------------------------------


@pytest.mark.parametrize("env_code", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("little", [True, False])
def test_gpkg_envelope_codes(env_code, little):
    blob = gpkg_blob(point_wkb((-51.2, -30.03)), env_code=env_code, little=little)
    assert parse_gpkg_geometry(blob) == ("Point", (-51.2, -30.03))


def test_gpkg_wkb_with_other_order_than_header():
    blob = gpkg_blob(polygon_wkb([SQUARE_RING], endian=">"), env_code=1)
    assert parse_gpkg_geometry(blob) == ("Polygon", [SQUARE_RING])


def test_gpkg_empty_returns_none():
    assert parse_gpkg_geometry(gpkg_blob(b"", empty=True)) is None
    assert parse_gpkg_geometry(gpkg_blob(point_wkb((0.0, 0.0)), empty=True, env_code=1)) is None


@pytest.mark.parametrize("env_code", [5, 6, 7])
def test_gpkg_invalid_envelope_raises(env_code):
    with pytest.raises(GeometryError):
        parse_gpkg_geometry(gpkg_blob(point_wkb((0.0, 0.0)), env_code=env_code))


def test_gpkg_bad_magic_and_extended_raise():
    with pytest.raises(GeometryError):
        parse_gpkg_geometry(gpkg_blob(point_wkb((0.0, 0.0)), magic=b"XX"))
    with pytest.raises(GeometryError):
        parse_gpkg_geometry(gpkg_blob(point_wkb((0.0, 0.0)), extended=True))


def test_gpkg_truncated_raises():
    blob = gpkg_blob(point_wkb((-51.2, -30.03)), env_code=4)
    for cut in (0, 3, 7, 8, 30, 60, 71):
        with pytest.raises(GeometryError):
            parse_gpkg_geometry(blob[:cut])
    with pytest.raises(GeometryError):
        parse_gpkg_geometry(blob[:-3])


def test_as_multipolygon():
    assert as_multipolygon("Polygon", [SQUARE_RING]) == [[SQUARE_RING]]
    assert as_multipolygon("MultiPolygon", [[SQUARE_RING]]) == [[SQUARE_RING]]
    gc = [("Point", (1.0, 2.0)), ("Polygon", [SQUARE_RING]), ("LineString", [(0.0, 0.0)])]
    assert as_multipolygon("GeometryCollection", gc) == [[SQUARE_RING]]
    assert as_multipolygon("Point", (1.0, 2.0)) is None
    assert as_multipolygon("LineString", [(0.0, 0.0)]) is None


# --- point in polygon ------------------------------------------------------


@pytest.mark.parametrize(
    "lat, lon, expected",
    [
        (-29.998, -50.998, True),  # inside, outside the hole
        (-29.995, -50.995, False),  # inside the hole
        (-30.0, -50.995, True),  # on the exterior edge
        (-29.996, -50.995, True),  # on the hole edge counts as inside
        (-30.0, -51.0, True),  # on a vertex
        (-29.995, -50.5, False),  # far outside
        (-29.995, -51.5, False),
    ],
)
def test_point_in_polygon_with_hole(lat, lon, expected):
    mp = [[SQUARE_RING, HOLE_RING]]
    assert point_in_multipolygon(lat, lon, mp) is expected


def test_point_on_edge_of_plain_square():
    assert point_in_multipolygon(-29.995, -51.0, SQUARE) is True
    assert point_in_multipolygon(-29.995, -50.99, SQUARE) is True
    assert point_in_multipolygon(-29.99, -50.99, SQUARE) is True
    assert point_in_multipolygon(-29.995, -50.9899999, SQUARE) is False
    assert point_in_multipolygon(-29.995, -51.00001, SQUARE) is False


def test_point_in_second_part_of_multipolygon():
    second = [[(-50.98, -30.0), (-50.97, -30.0), (-50.97, -29.99), (-50.98, -29.99)]]
    mp = [[SQUARE_RING], second]
    assert point_in_multipolygon(-29.995, -50.975, mp) is True
    assert point_in_multipolygon(-29.995, -50.985, mp) is False  # gap between parts


def test_point_in_open_ring_is_same_as_closed():
    open_ring = SQUARE_RING  # not repeating the first point
    assert point_in_multipolygon(-29.995, -50.995, [[open_ring]]) is True


# --- distance --------------------------------------------------------------


def haversine_m(lat1, lon1, lat2, lon2):
    radius = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _offset_west(lat, lon, meters):
    return lon - meters / (6371008.8 * math.pi / 180 * math.cos(math.radians(lat)))


@pytest.mark.parametrize("meters", [100.0, 1000.0, 10000.0])
def test_distance_west_of_square_matches_haversine(meters):
    mid_lat = (LAT0 + LAT1) / 2
    lon = _offset_west(mid_lat, LON0, meters)
    expected = haversine_m(mid_lat, lon, mid_lat, LON0)
    assert distance_to_multipolygon_m(mid_lat, lon, SQUARE) == pytest.approx(expected, rel=0.005)


def test_distance_to_corner_matches_haversine():
    lat = LAT1 + 0.007  # about 780 m north of the top edge
    lon = LON1 + 0.009  # about 870 m east of the right edge
    expected = haversine_m(lat, lon, LAT1, LON1)
    assert distance_to_multipolygon_m(lat, lon, SQUARE) == pytest.approx(expected, rel=0.005)


def test_distance_inside_is_zero():
    assert distance_to_multipolygon_m(-29.995, -50.995, SQUARE) == 0.0
    assert distance_to_multipolygon_m(-29.998, -50.998, [[SQUARE_RING, HOLE_RING]]) == 0.0


def test_distance_inside_hole_is_positive():
    lat, lon = -29.995, -50.995  # center of the hole; nearest hole edge is the west one
    d = distance_to_multipolygon_m(lat, lon, [[SQUARE_RING, HOLE_RING]])
    assert d == pytest.approx(haversine_m(lat, lon, lat, -50.996), rel=0.005)


def test_bbox_order():
    assert bbox(SQUARE) == (LAT0, LON0, LAT1, LON1)


def test_lower_bound_zero_inside_box_and_positive_far_away():
    box = bbox(SQUARE)
    assert distance_lower_bound_m(-29.995, -50.995, box) == 0.0
    far = distance_lower_bound_m(-29.995, -50.9, box)
    assert far == pytest.approx(haversine_m(-29.995, -50.9, -29.995, LON1), rel=0.01)


def test_lower_bound_never_exceeds_true_distance():
    rng = random.Random(20261223)
    checked_positive = 0
    for _ in range(200):
        clat = rng.uniform(-31.0, -29.0)
        clon = rng.uniform(-52.0, -50.0)
        ring = [
            (clon + rng.uniform(-0.02, 0.02), clat + rng.uniform(-0.02, 0.02)) for _ in range(5)
        ]
        mp = [[ring]]
        box = bbox(mp)
        lat = clat + rng.uniform(-0.1, 0.1)
        lon = clon + rng.uniform(-0.1, 0.1)
        true = distance_to_multipolygon_m(lat, lon, mp)
        bound = distance_lower_bound_m(lat, lon, box)
        assert 0.0 <= bound <= true
        if true > 0:
            checked_positive += 1
    assert checked_positive > 100


def test_distance_uses_the_ellipsoid_scales():
    from househunter.geo import meters_per_degree

    per_lat, per_lon = meters_per_degree(-30.0)
    # Meridian degree near 30°S is about 110.85 km; parallel degree about 96.49 km.
    assert per_lat == pytest.approx(110_852, rel=1e-4)
    assert per_lon == pytest.approx(96_486, rel=1e-4)
    square = [[[(-51.2, -30.0), (-51.19, -30.0), (-51.19, -29.99), (-51.2, -29.99)]]]
    # 0.01° south of the square: 1/100 of a meridian degree.
    assert distance_to_multipolygon_m(-30.01, -51.195, square) == pytest.approx(1108.5, rel=1e-3)


# --- hardening: non-finite values, nesting, declared counts, srs_id --------


def test_non_finite_coordinates_are_refused():
    nan, inf = float("nan"), float("inf")
    for bad in [(nan, -30.0), (-51.0, inf), (-51.0, -inf)]:
        with pytest.raises(GeometryError, match="non-finite"):
            parse_wkb(point_wkb(bad))
    ring = [(-51.0, -30.0), (nan, -30.0), (-50.99, -29.99), (-51.0, -30.0)]
    with pytest.raises(GeometryError, match="non-finite"):
        parse_wkb(polygon_wkb([ring]))
    with pytest.raises(GeometryError, match="non-finite"):
        parse_gpkg_geometry(gpkg_blob(point_wkb((nan, -30.0)), env_code=1))


def _nested_collections(levels: int) -> bytes:
    blob = point_wkb((-51.0, -30.0))
    for _ in range(levels):
        blob = multi_wkb(7, [blob])
    return blob


def test_deeply_nested_collections_are_refused_and_shallow_ones_work():
    kind, children = parse_wkb(_nested_collections(3))
    assert kind == "GeometryCollection" and children[0][0] == "GeometryCollection"
    assert parse_wkb(_nested_collections(32))[0] == "GeometryCollection"
    with pytest.raises(GeometryError, match="nested"):
        parse_wkb(_nested_collections(33))
    with pytest.raises(GeometryError, match="nested"):
        parse_wkb(_nested_collections(900))


def test_declared_counts_larger_than_the_data_are_refused_before_reading():
    huge = 2**31 - 1
    with pytest.raises(GeometryError):
        parse_wkb(b"\x01" + struct.pack("<II", 3, huge))  # polygon with 2**31-1 rings
    with pytest.raises(GeometryError):
        parse_wkb(b"\x01" + struct.pack("<II", 2, huge))  # linestring with 2**31-1 points
    with pytest.raises(GeometryError):
        parse_wkb(b"\x01" + struct.pack("<II", 7, huge))  # collection with 2**31-1 parts
    with pytest.raises(GeometryError):
        parse_wkb(b"\x01" + struct.pack("<II", 3, 1) + struct.pack("<I", huge))  # ring points


def test_gpkg_srs_id_follows_the_header_byte_order():
    assert gpkg_srs_id(gpkg_blob(point_wkb((0.0, 0.0)))) == 4326
    big_endian = b"GP\x00\x00" + struct.pack(">i", 31982) + point_wkb((0.0, 0.0))
    assert gpkg_srs_id(big_endian) == 31982
    with pytest.raises(GeometryError):
        gpkg_srs_id(b"GP")
    with pytest.raises(GeometryError):
        gpkg_srs_id(b"XX" + bytes(10))
