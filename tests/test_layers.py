from __future__ import annotations

import math
import random
import sqlite3
import struct
import time
from contextlib import closing

import pytest

from househunter import layers
from househunter.geo import bbox, distance_to_multipolygon_m, point_in_multipolygon
from househunter.layers import (
    Feature,
    LayerError,
    LayerIndex,
    keep_layers,
    list_layers,
    read_layer,
)
from househunter.project import to_utm

# Invented coordinates near lat -30.03, lon -51.20. Rings are (lon, lat).
LAT0, LON0 = -30.03, -51.20
SIDE = 0.001


def _ring(lon0: float, lat0: float, side: float) -> list[tuple[float, float]]:
    return [
        (lon0, lat0),
        (lon0 + side, lat0),
        (lon0 + side, lat0 + side),
        (lon0, lat0 + side),
        (lon0, lat0),
    ]


def _utm_ring(lat0: float, lon0: float, side: float) -> list[tuple[float, float]]:
    """The same square as _ring, in UTM zone 22S (EPSG:31982) easting/northing."""
    corners = [
        (lat0, lon0),
        (lat0, lon0 + side),
        (lat0 + side, lon0 + side),
        (lat0 + side, lon0),
        (lat0, lon0),
    ]
    return [to_utm(lat, lon, 22, True) for lat, lon in corners]


def _wkb_polygon(rings: list[list[tuple[float, float]]]) -> bytes:
    out = b"\x01" + struct.pack("<II", 3, len(rings))
    for ring in rings:
        out += struct.pack("<I", len(ring)) + b"".join(struct.pack("<dd", x, y) for x, y in ring)
    return out


def _wkb_multipolygon(polygons: list[list[list[tuple[float, float]]]]) -> bytes:
    return (
        b"\x01" + struct.pack("<II", 6, len(polygons)) + b"".join(_wkb_polygon(p) for p in polygons)
    )


def _wkb_point(x: float, y: float) -> bytes:
    return b"\x01" + struct.pack("<Idd", 1, x, y)


def _gpkg_blob(srs_id: int, wkb: bytes) -> bytes:
    # Magic "GP", version 0, flags 0b00000001 (little-endian, no envelope), srs_id, WKB.
    return b"GP" + bytes([0, 0b00000001]) + struct.pack("<i", srs_id) + wkb


def _make_gpkg(path, layers, attribute_tables=()):
    """layers: name -> (srs_id, rows); rows: (name, geometry blob or None)."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT, srs_id INTEGER PRIMARY KEY, "
            "organization TEXT, organization_coordsys_id INTEGER, definition TEXT, "
            "description TEXT)"
        )
        conn.execute(
            "CREATE TABLE gpkg_contents (table_name TEXT PRIMARY KEY, data_type TEXT, "
            "identifier TEXT, description TEXT, last_change TEXT, min_x REAL, min_y REAL, "
            "max_x REAL, max_y REAL, srs_id INTEGER)"
        )
        conn.execute(
            "CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, "
            "geometry_type_name TEXT, srs_id INTEGER, z INTEGER, m INTEGER, "
            "PRIMARY KEY (table_name, column_name))"
        )
        for name, (srs_id, rows) in layers.items():
            conn.execute(
                f'CREATE TABLE "{name}" (fid INTEGER PRIMARY KEY AUTOINCREMENT, '
                "geom BLOB, name TEXT)"
            )
            conn.executemany(
                f'INSERT INTO "{name}" (geom, name) VALUES (?, ?)',
                [(blob, label) for label, blob in rows],
            )
            conn.execute(
                "INSERT INTO gpkg_contents (table_name, data_type, identifier, srs_id) "
                "VALUES (?, 'features', ?, ?)",
                (name, name, srs_id),
            )
            conn.execute(
                "INSERT INTO gpkg_geometry_columns (table_name, column_name, "
                "geometry_type_name, srs_id, z, m) VALUES (?, 'geom', 'GEOMETRY', ?, 0, 0)",
                (name, srs_id),
            )
        for name in attribute_tables:
            conn.execute(f'CREATE TABLE "{name}" (fid INTEGER PRIMARY KEY, name TEXT)')
            conn.execute(
                "INSERT INTO gpkg_contents (table_name, data_type, identifier) "
                "VALUES (?, 'attributes', ?)",
                (name, name),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def gpkg(tmp_path):
    path = tmp_path / "camadas.gpkg"
    outer = _ring(LON0, LAT0, 0.01)
    hole = _ring(-51.198, -30.028, 0.006)
    longe = _ring(-51.10, -30.00, SIDE)
    _make_gpkg(
        path,
        {
            "wgs": (
                4326,
                [
                    ("donut", _gpkg_blob(4326, _wkb_polygon([outer, hole]))),
                    ("longe", _gpkg_blob(4326, _wkb_polygon([longe]))),
                ],
            ),
            "utm": (
                31982,
                [("quadra", _gpkg_blob(31982, _wkb_polygon([_utm_ring(LAT0, LON0, SIDE)])))],
            ),
            "misto": (
                4326,
                [
                    ("ponto", _gpkg_blob(4326, _wkb_point(LON0, LAT0))),
                    ("quadra", _gpkg_blob(4326, _wkb_polygon([_ring(LON0, LAT0, SIDE)]))),
                ],
            ),
        },
        attribute_tables=("notas",),
    )
    return path


def test_list_layers_returns_feature_tables_only(gpkg):
    assert list_layers(gpkg) == ["misto", "utm", "wgs"]


def test_read_layer_attributes_and_wgs84_coordinates(gpkg):
    features = read_layer(gpkg, "wgs", ("name",))
    assert [f.attributes for f in features] == [{"name": "donut"}, {"name": "longe"}]
    assert all(isinstance(f, Feature) for f in features)
    ring = features[0].polygons[0][0]
    assert ring[0] == (LON0, LAT0)
    min_lat, min_lon, max_lat, max_lon = features[0].box
    assert (min_lat, min_lon) == pytest.approx((LAT0, LON0))
    assert (max_lat, max_lon) == pytest.approx((LAT0 + 0.01, LON0 + 0.01))


def test_read_layer_without_attributes_returns_empty_dict(gpkg):
    features = read_layer(gpkg, "wgs")
    assert features[0].attributes == {}


def test_read_utm_layer_converts_vertices_to_lat_lon(gpkg):
    (feature,) = read_layer(gpkg, "utm", ("name",))
    assert feature.attributes == {"name": "quadra"}
    expected = [(LAT0, LON0), (LAT0, LON0 + SIDE), (LAT0 + SIDE, LON0 + SIDE), (LAT0 + SIDE, LON0)]
    ring = feature.polygons[0][0]
    for (lon, lat), (exp_lat, exp_lon) in zip(ring, expected, strict=False):
        assert lat == pytest.approx(exp_lat, abs=1e-6)
        assert lon == pytest.approx(exp_lon, abs=1e-6)


def test_point_rows_are_skipped(gpkg):
    features = read_layer(gpkg, "misto", ("name",))
    assert [f.attributes["name"] for f in features] == ["quadra"]


def test_containing_inside_outside_and_hole(gpkg):
    index = LayerIndex(read_layer(gpkg, "wgs", ("name",)))
    assert len(index) == 2
    solid = index.containing(-30.0255, -51.1995)
    assert [f.attributes["name"] for f in solid] == ["donut"]
    assert index.containing(-30.025, -51.195) == []  # inside the hole
    assert index.containing(-30.04, -51.195) == []  # outside the donut
    longe = index.containing(-29.9995, -51.0995)
    assert [f.attributes["name"] for f in longe] == ["longe"]


def test_nearest_distance_matches_brute_force(gpkg):
    features = read_layer(gpkg, "wgs") + read_layer(gpkg, "utm")
    index = LayerIndex(features)
    rng = random.Random(20261224)
    for _ in range(300):
        lat = rng.uniform(-30.10, -29.95)
        lon = rng.uniform(-51.25, -51.05)
        brute = min(distance_to_multipolygon_m(lat, lon, f.polygons) for f in features)
        got = index.nearest_distance_m(lat, lon)
        assert got == pytest.approx(brute, abs=1e-6)
        if any(point_in_multipolygon(lat, lon, f.polygons) for f in features):
            assert got == 0.0


def test_nearest_is_zero_inside_and_positive_in_hole(gpkg):
    features = read_layer(gpkg, "wgs")
    index = LayerIndex(features)
    assert index.nearest_distance_m(-30.0255, -51.1995) == 0.0
    hole_lat, hole_lon = -30.025, -51.195
    brute = min(distance_to_multipolygon_m(hole_lat, hole_lon, f.polygons) for f in features)
    assert brute > 0.0
    assert index.nearest_distance_m(hole_lat, hole_lon) == pytest.approx(brute, abs=1e-6)


def test_nearest_max_m_cutoff(gpkg):
    features = read_layer(gpkg, "wgs")
    index = LayerIndex(features)
    lat, lon = -30.04, -51.195
    expected = min(distance_to_multipolygon_m(lat, lon, f.polygons) for f in features)
    assert expected > 1000.0
    assert index.nearest_distance_m(lat, lon, max_m=expected / 2) is None
    assert index.nearest_distance_m(lat, lon, max_m=expected * 2) == pytest.approx(
        expected, abs=1e-6
    )


def test_empty_index():
    index = LayerIndex([])
    assert len(index) == 0
    assert index.nearest_distance_m(-30.0, -51.0) is None
    assert index.containing(-30.0, -51.0) == []


def test_unknown_column_raises(gpkg):
    with pytest.raises(LayerError, match="nope"):
        read_layer(gpkg, "wgs", ("nope",))


def test_unknown_or_non_feature_table_raises(gpkg):
    with pytest.raises(LayerError):
        read_layer(gpkg, "inexistente")
    with pytest.raises(LayerError):
        read_layer(gpkg, "notas")


def test_not_a_geopackage_raises(tmp_path):
    plain = tmp_path / "plain.sqlite"
    conn = sqlite3.connect(plain)
    conn.execute("CREATE TABLE x (a INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(LayerError):
        list_layers(plain)
    with pytest.raises(LayerError):
        read_layer(plain, "x")

    text = tmp_path / "texto.gpkg"
    text.write_text("isto nao e um banco de dados")
    with pytest.raises(LayerError):
        list_layers(text)

    with pytest.raises(LayerError):
        list_layers(tmp_path / "ausente.gpkg")


def test_unsupported_srs_raises(tmp_path):
    path = tmp_path / "srs.gpkg"
    _make_gpkg(
        path,
        {"estranho": (99999, [("x", _gpkg_blob(99999, _wkb_polygon([_ring(LON0, LAT0, SIDE)])))])},
    )
    with pytest.raises(LayerError, match="99999"):
        read_layer(path, "estranho")


def test_bad_geometry_reports_table_and_rowid(tmp_path):
    path = tmp_path / "ruim.gpkg"
    _make_gpkg(path, {"ruim": (4326, [("x", b"XXXXXXXXXXXX")])})
    with pytest.raises(LayerError, match=r"'ruim' rowid 1"):
        read_layer(path, "ruim")


def test_performance_2000_squares_500_queries(tmp_path):
    path = tmp_path / "grade.gpkg"
    rows = []
    for r in range(40):
        for c in range(50):
            ring = _ring(-51.30 + c * 0.002, -30.10 + r * 0.002, 0.001)
            rows.append((f"q{r}-{c}", _gpkg_blob(4326, _wkb_polygon([ring]))))
    _make_gpkg(path, {"grade": (4326, rows)})

    rng = random.Random(7)
    queries = [(rng.uniform(-30.12, -30.00), rng.uniform(-51.32, -51.18)) for _ in range(500)]

    start = time.perf_counter()
    index = LayerIndex(read_layer(path, "grade"))
    assert len(index) == 2000
    for lat, lon in queries:
        index.nearest_distance_m(lat, lon)
    elapsed = time.perf_counter() - start
    assert elapsed < 2.0


# --- hardening ---------------------------------------------------------------


def test_non_finite_vertex_in_gpkg_raises_naming_the_table(tmp_path):
    path = tmp_path / "nan.gpkg"
    ring = _ring(LON0, LAT0, SIDE)
    ring[1] = (float("nan"), LAT0)
    _make_gpkg(path, {"suja": (4326, [("x", _gpkg_blob(4326, _wkb_polygon([ring])))])})
    with pytest.raises(LayerError, match="'suja' rowid 1"):
        read_layer(path, "suja")


def test_converted_vertex_outside_wgs84_raises_naming_the_table(tmp_path):
    path = tmp_path / "fora.gpkg"
    ring = _ring(LON0, 95.0, SIDE)  # latitude 95 in a geographic layer
    _make_gpkg(path, {"fora": (4326, [("x", _gpkg_blob(4326, _wkb_polygon([ring])))])})
    with pytest.raises(LayerError, match="'fora' rowid 1.*WGS 84"):
        read_layer(path, "fora")


def test_projection_arithmetic_failure_raises_layer_error_with_table(tmp_path):
    path = tmp_path / "estouro.gpkg"
    ring = [(1e300, 1e300), (1e300, 1e300 + 1), (1e300 + 1, 1e300), (1e300, 1e300)]
    _make_gpkg(path, {"estouro": (31982, [("x", _gpkg_blob(31982, _wkb_polygon([ring])))])})
    with pytest.raises(LayerError, match="'estouro' rowid 1"):
        read_layer(path, "estouro")


def test_blob_srs_different_from_the_table_raises(tmp_path):
    path = tmp_path / "srs.gpkg"
    ring = _utm_ring(LAT0, LON0, SIDE)
    _make_gpkg(path, {"trocado": (31982, [("x", _gpkg_blob(4326, _wkb_polygon([ring])))])})
    with pytest.raises(LayerError, match="srs_id 4326.*31982"):
        read_layer(path, "trocado")


def test_blob_srs_zero_or_undefined_is_accepted(tmp_path):
    path = tmp_path / "srs0.gpkg"
    ring = _utm_ring(LAT0, LON0, SIDE)
    rows = [
        ("zero", _gpkg_blob(0, _wkb_polygon([ring]))),
        ("menos um", _gpkg_blob(-1, _wkb_polygon([ring]))),
    ]
    _make_gpkg(path, {"indefinido": (31982, rows)})
    assert [f.attributes["name"] for f in read_layer(path, "indefinido", ("name",))] == [
        "zero",
        "menos um",
    ]


def _big_features(count: int) -> list[Feature]:
    """Triangles whose boxes all cover the whole extent (1 degree square), plus small squares."""
    low_lon, low_lat = LON0 - 0.5, LAT0 - 0.5
    features = []
    for k in range(count):
        ring = [
            (low_lon, low_lat),
            (low_lon + 1.0, low_lat + 0.001 * k),
            (low_lon + 1.0, low_lat + 1.0),
            (low_lon, low_lat),
        ]
        features.append(
            Feature({"i": k}, [[ring]], (low_lat, low_lon, low_lat + 1.0, low_lon + 1.0))
        )
    for k in range(4):
        ring = _ring(LON0 + 0.1 * k, LAT0, 0.02)
        box = (LAT0, LON0 + 0.1 * k, LAT0 + 0.02, LON0 + 0.1 * k + 0.02)
        features.append(Feature({"i": count + k}, [[ring]], box))
    return features


def test_features_covering_the_extent_are_kept_out_of_the_grid():
    features = _big_features(32)
    start = time.perf_counter()
    index = LayerIndex(features)
    assert time.perf_counter() - start < 1.0
    assert len(index._large) == 32  # the four small squares are in the grid

    rng = random.Random(3)
    for _ in range(200):
        lat = rng.uniform(LAT0 - 0.6, LAT0 + 0.6)
        lon = rng.uniform(LON0 - 0.6, LON0 + 0.6)
        brute = min(distance_to_multipolygon_m(lat, lon, f.polygons) for f in features)
        assert index.nearest_distance_m(lat, lon) == pytest.approx(brute, abs=1e-6)
        inside = [
            f.attributes["i"] for f in features if point_in_multipolygon(lat, lon, f.polygons)
        ]
        assert [f.attributes["i"] for f in index.containing(lat, lon)] == inside


def _blob_feature(rng, lat, lon, size, vertices):
    """An uneven outline around a point with a hole of the same kind, both unclosed."""

    def ring(scale):
        turns = [2 * math.pi * k / vertices for k in range(vertices)]
        far = [scale * rng.uniform(0.6, 1.0) for _ in turns]
        return [
            (lon + d * math.cos(a), lat + d * math.sin(a)) for d, a in zip(far, turns, strict=True)
        ]

    polygons = [[ring(size), ring(size * 0.4)]]
    return Feature({}, polygons, bbox(polygons))


def test_the_index_answers_as_every_edge_does():
    # Outlines of many vertices with holes, some of them overlapping, and points in,
    # between, on a vertex and far out of the layer.
    rng = random.Random(41)
    features = [
        _blob_feature(rng, LAT0 + rng.uniform(-0.1, 0.1), LON0 + rng.uniform(-0.1, 0.1), size, n)
        for size, n in [(0.05, 700), (0.03, 200), (0.004, 40), (0.0005, 5)] * 4
    ]
    index = LayerIndex(features)
    points = [(LAT0 + rng.uniform(-0.2, 0.2), LON0 + rng.uniform(-0.2, 0.2)) for _ in range(250)]
    points += [(y, x) for f in features for x, y in f.polygons[0][1][:3]]
    points += [(LAT0 + 3.0, LON0), (LAT0 - 1.0, LON0 - 2.0)]
    zeros = 0
    for lat, lon in points:
        holding = [f for f in features if point_in_multipolygon(lat, lon, f.polygons)]
        assert index.containing(lat, lon) == holding
        brute = min(distance_to_multipolygon_m(lat, lon, f.polygons) for f in features)
        assert index.nearest_distance_m(lat, lon) == pytest.approx(brute, abs=1e-6)
        zeros += brute == 0.0
    assert 50 < zeros < len(points) - 50


def test_keep_layers_leaves_a_geopackage_with_only_those(gpkg):
    before = {name: read_layer(gpkg, name, ("name",)) for name in ("utm", "wgs")}
    # A table that the file never had is not invented.
    assert keep_layers(gpkg, ["wgs", "utm", "absent"])
    assert list_layers(gpkg) == ["utm", "wgs"]
    assert {name: read_layer(gpkg, name, ("name",)) for name in before} == before
    with closing(sqlite3.connect(gpkg)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert not tables & {"misto", "notas"}
        assert conn.execute("SELECT COUNT(*) FROM gpkg_contents").fetchone() == (2,)
    done = gpkg.read_bytes()
    assert not keep_layers(gpkg, ["wgs", "utm"])
    assert gpkg.read_bytes() == done


def test_keep_layers_leaves_the_file_alone_when_it_cannot_finish(gpkg, monkeypatch):
    before = gpkg.read_bytes()
    assert not keep_layers(gpkg, ["absent"])  # never an empty file

    def in_use(*args):
        raise PermissionError("open in another program")

    monkeypatch.setattr(layers.os, "replace", in_use)
    with pytest.raises(OSError, match="another program"):
        keep_layers(gpkg, ["wgs"])
    assert gpkg.read_bytes() == before
    assert [p.name for p in gpkg.parent.iterdir()] == [gpkg.name]
