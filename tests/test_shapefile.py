from __future__ import annotations

import io
import struct
import time
import zipfile
from pathlib import Path

import pytest

from househunter import shapefile
from househunter.geo import point_in_multipolygon
from househunter.layers import Feature, LayerError
from househunter.project import from_prj
from househunter.shapefile import group_by_name, read_shapefile_zip

PRJ_TM = (
    'PROJCS["TM-LOCAL",GEOGCS["GCS_SIRGAS_2000",DATUM["D_SIRGAS_2000",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
    'PARAMETER["False_Easting",300000.0],PARAMETER["False_Northing",5000000.0],'
    'PARAMETER["Central_Meridian",-51.0],PARAMETER["Scale_Factor",0.999995],'
    'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
)
PRJ_WGS84 = (
    'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,'
    '298.257223563]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
)

TM = from_prj(PRJ_TM)
assert TM is not None

# Invented coordinates near lat -30.03, lon -51.20. Points are (lon, lat).
LAT0, LON0 = -30.03, -51.20
TOL = 1e-7
NAME_FIELDS = [("NOME", "C", 30, 0)]


def _square(lon0: float, lat0: float, side: float) -> list[tuple[float, float]]:
    """Closed (lon, lat) square, counter-clockwise."""
    return [
        (lon0, lat0),
        (lon0 + side, lat0),
        (lon0 + side, lat0 + side),
        (lon0, lat0 + side),
        (lon0, lat0),
    ]


def _project(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """(lon, lat) ring to projected (x, y) with the local Transverse Mercator."""
    return [TM.forward(lat, lon) for lon, lat in ring]


def _orient(ring: list[tuple[float, float]], clockwise: bool) -> list[tuple[float, float]]:
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring[:-1], ring[1:], strict=True))
    return ring if (area < 0) == clockwise else ring[::-1]


def _assert_ring_close(actual: list[tuple[float, float]], expected: list[tuple[float, float]]):
    assert len(actual) == len(expected)
    for ax, ay in actual:
        assert any(abs(ax - ex) <= TOL and abs(ay - ey) <= TOL for ex, ey in expected)


def _polygon_content(rings: list[list[tuple[float, float]]], shape_type: int = 5) -> bytes:
    """A Polygon, PolygonZ or PolygonM record content (little-endian)."""
    parts: list[int] = []
    points: list[tuple[float, float]] = []
    for ring in rings:
        parts.append(len(points))
        points.extend(ring)
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    content = struct.pack("<i", shape_type)
    content += struct.pack("<4d", min(xs), min(ys), max(xs), max(ys))
    content += struct.pack("<ii", len(rings), len(points))
    content += struct.pack(f"<{len(parts)}i", *parts)
    content += struct.pack(f"<{2 * len(points)}d", *[c for p in points for c in p])
    if shape_type in (15, 25):  # Z or M range and array: read and ignored
        content += struct.pack("<2d", 0.0, 0.0) + struct.pack(
            f"<{len(points)}d", *[0.0] * len(points)
        )
    return content


def _shp(contents: list[bytes], shape_type: int = 5) -> bytes:
    body = b"".join(
        struct.pack(">ii", number, len(content) // 2) + content
        for number, content in enumerate(contents, 1)
    )
    total = 100 + len(body)
    header = (
        struct.pack(">i", 9994)
        + b"\x00" * 20
        + struct.pack(">i", total // 2)
        + struct.pack("<ii", 1000, shape_type)
        + struct.pack("<8d", *([0.0] * 8))
    )
    return header + body


def _dbf(
    fields: list[tuple[str, str, int, int]],
    rows: list[list[str]],
    deleted: tuple[int, ...] = (),
    encoding: str = "latin-1",
) -> bytes:
    """A dBase III table. fields: (name, type, length, decimals); rows: text values."""
    record_size = 1 + sum(length for _, _, length, _ in fields)
    header_size = 32 + 32 * len(fields) + 1
    out = struct.pack("<BBBBIHH", 3, 126, 1, 1, len(rows), header_size, record_size)
    out += b"\x00" * 20
    for name, kind, length, decimals in fields:
        out += name.encode("ascii").ljust(11, b"\x00") + kind.encode("ascii")
        out += b"\x00" * 4 + bytes([length, decimals]) + b"\x00" * 14
    out += b"\x0d"
    for index, row in enumerate(rows):
        out += b"*" if index in deleted else b" "
        for (_, kind, length, _), value in zip(fields, row, strict=True):
            raw = value.encode(encoding)
            pad = b" " * (length - len(raw))
            out += pad + raw if kind in "NFDL" else raw + pad
    return out


def _files(
    contents: list[bytes],
    rows: list[list[str]],
    *,
    fields: list[tuple[str, str, int, int]] = NAME_FIELDS,
    prj: str | None = PRJ_TM,
    shape_type: int = 5,
    encoding: str = "latin-1",
    cpg: str | None = None,
    deleted: tuple[int, ...] = (),
) -> dict[str, bytes]:
    files = {
        "bairros/Bairros.SHP": _shp(contents, shape_type),
        "bairros/bairros.dbf": _dbf(fields, rows, deleted, encoding),
    }
    if prj is not None:
        files["bairros/bairros.prj"] = prj.encode("ascii")
    if cpg is not None:
        files["bairros/bairros.cpg"] = cpg.encode("ascii")
    return files


def _zip(tmp_path: Path, files: dict[str, bytes], name: str = "bairros.zip") -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for member, data in files.items():
            zf.writestr(member, data)
    return path


def _projected_neighborhoods() -> dict[str, bytes]:
    # Bairro Exemplo: a square outer ring (clockwise) with one hole (counter-clockwise).
    outer = _orient(_project(_square(LON0, LAT0, 0.004)), clockwise=True)
    hole = _orient(_project(_square(LON0 + 0.001, LAT0 + 0.001, 0.001)), clockwise=False)
    # Centro Exemplo: two separate squares in two records.
    left = _orient(_project(_square(LON0 + 0.01, LAT0, 0.002)), clockwise=True)
    right = _orient(_project(_square(LON0 + 0.02, LAT0, 0.002)), clockwise=True)
    return _files(
        [_polygon_content([outer, hole]), _polygon_content([left]), _polygon_content([right])],
        [["Bairro Exemplo"], ["Centro Exemplo"], ["Centro Exemplo"]],
    )


def test_reads_projected_polygons_with_hole_in_file_order(tmp_path: Path):
    path = _zip(tmp_path, _projected_neighborhoods())

    features = read_shapefile_zip(path, name_field="NOME")

    assert [f.attributes["NOME"] for f in features] == [
        "Bairro Exemplo",
        "Centro Exemplo",
        "Centro Exemplo",
    ]
    bairro = features[0]
    assert len(bairro.polygons) == 1
    assert len(bairro.polygons[0]) == 2  # outer ring and its hole
    _assert_ring_close(bairro.polygons[0][0], _square(LON0, LAT0, 0.004))
    _assert_ring_close(bairro.polygons[0][1], _square(LON0 + 0.001, LAT0 + 0.001, 0.001))
    assert bairro.box == pytest.approx((LAT0, LON0, LAT0 + 0.004, LON0 + 0.004), abs=TOL)


def test_group_by_name_joins_records_with_the_same_name(tmp_path: Path):
    features = read_shapefile_zip(_zip(tmp_path, _projected_neighborhoods()), name_field="NOME")

    grouped = group_by_name(features, "NOME")

    assert list(grouped) == ["Bairro Exemplo", "Centro Exemplo"]
    centro = grouped["Centro Exemplo"]
    assert len(centro.polygons) == 2
    _assert_ring_close(centro.polygons[0][0], _square(LON0 + 0.01, LAT0, 0.002))
    _assert_ring_close(centro.polygons[1][0], _square(LON0 + 0.02, LAT0, 0.002))
    expected_box = (LAT0, LON0 + 0.01, LAT0 + 0.002, LON0 + 0.022)
    assert centro.box == pytest.approx(expected_box, abs=TOL)


def test_point_in_multipolygon_inside_outside_and_hole(tmp_path: Path):
    features = read_shapefile_zip(_zip(tmp_path, _projected_neighborhoods()), name_field="NOME")
    polygons = features[0].polygons

    assert point_in_multipolygon(LAT0 + 0.0035, LON0 + 0.0035, polygons)  # inside the outer ring
    assert not point_in_multipolygon(LAT0 + 0.0015, LON0 + 0.0015, polygons)  # inside the hole
    assert not point_in_multipolygon(LAT0 + 0.01, LON0 + 0.01, polygons)  # outside


def test_geographic_prj_uses_lon_lat_as_is(tmp_path: Path):
    ring = _orient(_square(LON0, LAT0, 0.002), clockwise=True)
    files = _files([_polygon_content([ring])], [["Geo"]], prj=PRJ_WGS84)

    feature = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")[0]

    _assert_ring_close(feature.polygons[0][0], _square(LON0, LAT0, 0.002))


@pytest.mark.parametrize("shape_type", [15, 25])
def test_polygon_z_and_m_records_are_read_like_polygons(tmp_path: Path, shape_type: int):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    files = _files([_polygon_content([ring], shape_type)], [["Zeta"]], shape_type=shape_type)

    feature = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")[0]

    assert feature.attributes == {"NOME": "Zeta"}
    _assert_ring_close(feature.polygons[0][0], _square(LON0, LAT0, 0.001))


def test_deleted_and_null_records_are_skipped_with_their_shapes(tmp_path: Path):
    alfa = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    beta = _orient(_project(_square(LON0 + 0.01, LAT0, 0.001)), clockwise=True)
    gama = _orient(_project(_square(LON0 + 0.02, LAT0, 0.001)), clockwise=True)
    files = _files(
        [
            _polygon_content([alfa]),
            _polygon_content([beta]),
            struct.pack("<i", 0),  # Null shape
            _polygon_content([gama]),
        ],
        [["Alfa"], ["Beta"], ["Nulo"], ["Gama"]],
        deleted=(1,),
    )

    features = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")

    assert [f.attributes["NOME"] for f in features] == ["Alfa", "Gama"]
    _assert_ring_close(features[1].polygons[0][0], _square(LON0 + 0.02, LAT0, 0.001))


def test_utf8_cpg_decodes_accented_names(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    files = _files([_polygon_content([ring])], [["São Exemplo"]], encoding="utf-8", cpg="UTF-8")

    feature = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")[0]

    assert feature.attributes["NOME"] == "São Exemplo"


def test_latin1_is_the_default_text_encoding(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    files = _files([_polygon_content([ring])], [["São Exemplo"]], encoding="latin-1")

    feature = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")[0]

    assert feature.attributes["NOME"] == "São Exemplo"


def test_attribute_types_are_converted(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    fields = [
        ("NOME", "C", 20, 0),
        ("AREA", "N", 10, 2),
        ("QTD", "N", 5, 0),
        ("DATA", "D", 8, 0),
        ("FLAG", "L", 1, 0),
    ]
    files = _files(
        [_polygon_content([ring]), _polygon_content([ring])],
        [
            ["Alfa", "     12.50", "3", "20240503", "T"],
            ["Beta", "", "", "", "?"],
        ],
        fields=fields,
    )

    features = read_shapefile_zip(
        _zip(tmp_path, files), name_field="NOME", attributes=("AREA", "QTD", "DATA", "FLAG")
    )

    assert features[0].attributes == {
        "NOME": "Alfa",
        "AREA": 12.5,
        "QTD": 3,
        "DATA": "20240503",
        "FLAG": True,
    }
    assert features[1].attributes == {
        "NOME": "Beta",
        "AREA": None,
        "QTD": None,
        "DATA": None,
        "FLAG": None,
    }


def test_only_requested_columns_are_kept(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    fields = [("NOME", "C", 20, 0), ("AREA", "N", 10, 2)]
    files = _files([_polygon_content([ring])], [["Alfa", "4.00"]], fields=fields)

    feature = read_shapefile_zip(_zip(tmp_path, files), attributes=("AREA",))[0]

    assert feature.attributes == {"AREA": 4.0}


def test_hole_without_outer_ring_becomes_its_own_polygon(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=False)
    files = _files([_polygon_content([ring])], [["Orfao"]])

    feature = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")[0]

    assert len(feature.polygons) == 1
    _assert_ring_close(feature.polygons[0][0], _square(LON0, LAT0, 0.001))


def test_missing_prj_raises(tmp_path: Path):
    files = _projected_neighborhoods()
    del files["bairros/bairros.prj"]

    with pytest.raises(LayerError, match=r"\.prj"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_unsupported_shape_type_point_raises(tmp_path: Path):
    point = struct.pack("<idd", 1, LON0, LAT0)
    files = _files([point], [["Ponto"]], shape_type=1)

    with pytest.raises(LayerError, match="Point"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_truncated_shp_raises(tmp_path: Path):
    files = _projected_neighborhoods()
    files["bairros/Bairros.SHP"] = files["bairros/Bairros.SHP"][:-40]

    with pytest.raises(LayerError):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_record_and_shape_count_mismatch_raises(tmp_path: Path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    files = _files([_polygon_content([ring]), _polygon_content([ring])], [["Alfa"]])

    with pytest.raises(LayerError, match="shapes"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_unknown_attribute_raises(tmp_path: Path):
    with pytest.raises(LayerError, match="INEXISTENTE"):
        read_shapefile_zip(
            _zip(tmp_path, _projected_neighborhoods()),
            name_field="NOME",
            attributes=("INEXISTENTE",),
        )


def test_several_shapefiles_in_one_zip_raise(tmp_path: Path):
    files = _projected_neighborhoods()
    files["outro/outro.shp"] = files["bairros/Bairros.SHP"]

    with pytest.raises(LayerError, match=".shp"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_group_by_name_skips_features_without_a_name():
    box = (LAT0, LON0, LAT0 + 0.001, LON0 + 0.001)
    ring = _square(LON0, LAT0, 0.001)
    named = Feature({"NOME": "A"}, [[ring]], box)
    nameless = Feature({"NOME": ""}, [[ring]], box)
    missing = Feature({}, [[ring]], box)

    assert list(group_by_name([named, nameless, missing], "NOME")) == ["A"]


# --- hardening ---------------------------------------------------------------


def _set_u16(data: bytes, offset: int, value: int) -> bytes:
    return data[:offset] + struct.pack("<H", value) + data[offset + 2 :]


def _raw_polygon(parts: list[int], points: list[tuple[float, float]]) -> bytes:
    """A Polygon record with an arbitrary parts array (projected x, y points)."""
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    content = struct.pack("<i", 5) + struct.pack("<4d", min(xs), min(ys), max(xs), max(ys))
    content += struct.pack("<ii", len(parts), len(points))
    content += struct.pack(f"<{len(parts)}i", *parts)
    return content + struct.pack(f"<{2 * len(points)}d", *[c for p in points for c in p])


def _square_points() -> list[tuple[float, float]]:
    return _project(_orient(_square(LON0, LAT0, 0.001), clockwise=True))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_coordinates_in_a_record_raise(tmp_path, bad):
    ring = _square_points()
    ring[1] = (bad, ring[1][1])
    files = _files([_polygon_content([ring])], [["Infinito"]])

    with pytest.raises(LayerError, match="non-finite"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_geographic_vertex_outside_wgs84_raises(tmp_path):
    ring = _orient(_square(LON0, 95.0, 0.002), clockwise=True)
    files = _files([_polygon_content([ring])], [["Fora"]], prj=PRJ_WGS84)

    with pytest.raises(LayerError, match="WGS 84"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_projection_failure_names_the_shapefile(tmp_path):
    ring = [(1e300, 1e300), (1e300, 1e300 + 1), (1e300 + 1, 1e300), (1e300, 1e300)]
    files = _files([_polygon_content([ring])], [["Estouro"]])

    with pytest.raises(LayerError, match="bairros/Bairros.SHP"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


@pytest.mark.parametrize("cpg", ["rot13", "base64", "hex", "nao-existe"])
def test_cpg_must_name_a_text_encoding(tmp_path, cpg):
    files = _projected_neighborhoods()
    files["bairros/bairros.cpg"] = cpg.encode("ascii")

    with pytest.raises(LayerError, match="cpg"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_dbf_bytes_that_are_not_utf8_with_utf8_cpg_raise(tmp_path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    files = _files([_polygon_content([ring])], [["São Exemplo"]], encoding="latin-1", cpg="UTF-8")

    with pytest.raises(LayerError, match="not valid"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_dbf_header_length_must_match_the_fields(tmp_path):
    dbf = _projected_neighborhoods()["bairros/bairros.dbf"]
    header = 32 + 32 * 1 + 1  # one field
    assert struct.unpack_from("<H", dbf, 8)[0] == header
    for bad in (0, header - 1, len(dbf) + 1):
        files = _projected_neighborhoods()
        files["bairros/bairros.dbf"] = _set_u16(dbf, 8, bad)
        with pytest.raises(LayerError, match="header"):
            read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_dbf_record_length_must_be_the_sum_of_the_fields(tmp_path):
    files = _projected_neighborhoods()
    dbf = files["bairros/bairros.dbf"]
    files["bairros/bairros.dbf"] = _set_u16(dbf, 10, struct.unpack_from("<H", dbf, 10)[0] + 1)

    with pytest.raises(LayerError, match="record length"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_dbf_header_padding_is_accepted_and_short_file_is_refused(tmp_path):
    files = _projected_neighborhoods()
    dbf = files["bairros/bairros.dbf"]
    header = 65
    padded = dbf[:header] + b"\x00\x00" + dbf[header:]
    files["bairros/bairros.dbf"] = _set_u16(padded, 8, header + 2)
    assert len(read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")) == 3

    files["bairros/bairros.dbf"] = dbf[:-5]
    with pytest.raises(LayerError, match="truncated"):
        read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")


def test_member_above_the_size_limit_is_refused_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(shapefile, "MAX_MEMBER_BYTES", 64)

    with pytest.raises(LayerError, match="limit"):
        read_shapefile_zip(_zip(tmp_path, _projected_neighborhoods()), name_field="NOME")


def test_member_larger_than_its_declared_size_is_refused(tmp_path, monkeypatch):
    path = _zip(tmp_path, {"a.prj": b"x" * 200})
    with zipfile.ZipFile(path) as zf:
        zf.getinfo("a.prj").file_size = 10  # the directory declares 10 bytes
        # The member itself yields 200 bytes, so the bounded read must catch it.
        monkeypatch.setattr(zf, "open", lambda name: io.BytesIO(b"x" * 200))

        with pytest.raises(LayerError, match="declared"):
            shapefile._read_member(zf, "a.prj")


def test_nan_in_a_numeric_field_raises(tmp_path):
    ring = _orient(_project(_square(LON0, LAT0, 0.001)), clockwise=True)
    fields = [("NOME", "C", 20, 0), ("AREA", "N", 10, 2)]
    files = _files([_polygon_content([ring])], [["Alfa", "nan"]], fields=fields)

    with pytest.raises(LayerError, match="bad number"):
        read_shapefile_zip(_zip(tmp_path, files), attributes=("AREA",))


def test_assembling_2000_outers_with_2000_holes_is_fast_and_pairs_them(tmp_path):
    rings = []
    holes = []
    for k in range(2000):
        lon0 = LON0 + (k % 50) * 0.002
        lat0 = LAT0 + (k // 50) * 0.002
        rings.append(_orient(_project(_square(lon0, lat0, 0.001)), clockwise=True))
        holes.append(_orient(_project(_square(lon0 + 0.0003, lat0 + 0.0003, 0.0004)), False))
    files = _files([_polygon_content(rings + holes)], [["Grade"]])

    start = time.perf_counter()
    (feature,) = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")
    assert time.perf_counter() - start < 3.0

    assert len(feature.polygons) == 2000
    for k, polygon in enumerate(feature.polygons):
        assert len(polygon) == 2
        lon0 = LON0 + (k % 50) * 0.002
        lat0 = LAT0 + (k // 50) * 0.002
        _assert_ring_close(polygon[0], _square(lon0, lat0, 0.001))
        _assert_ring_close(polygon[1], _square(lon0 + 0.0003, lat0 + 0.0003, 0.0004))


def test_hole_inside_two_nested_outers_belongs_to_the_smaller_one(tmp_path):
    big = _orient(_project(_square(LON0, LAT0, 0.004)), clockwise=True)
    small = _orient(_project(_square(LON0 + 0.001, LAT0 + 0.001, 0.002)), clockwise=True)
    hole = _orient(_project(_square(LON0 + 0.0015, LAT0 + 0.0015, 0.0005)), clockwise=False)
    files = _files([_polygon_content([big, small, hole])], [["Ninho"]])

    (feature,) = read_shapefile_zip(_zip(tmp_path, files), name_field="NOME")

    assert len(feature.polygons) == 2
    assert len(feature.polygons[0]) == 1  # the big outer has no hole
    assert len(feature.polygons[1]) == 2  # the small outer owns the hole
    _assert_ring_close(feature.polygons[1][0], _square(LON0 + 0.001, LAT0 + 0.001, 0.002))


def _record_with_parts(parts: list[int]) -> dict[str, bytes]:
    return _files([_raw_polygon(parts, _square_points())], [["Partes"]])


@pytest.mark.parametrize(
    "parts",
    [
        [0, 3, 2],  # decreasing
        [0, 7],  # beyond numPoints (5)
        [1, 3],  # does not start at 0
        [],  # points but no parts
    ],
)
def test_invalid_parts_index_array_raises(tmp_path, parts):
    with pytest.raises(LayerError):
        read_shapefile_zip(_zip(tmp_path, _record_with_parts(parts)), name_field="NOME")
