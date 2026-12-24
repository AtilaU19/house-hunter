"""Polygon layers read from a shapefile inside a .zip archive. Standard library only.

The archive holds one shapefile: a .shp with its .dbf and .prj (a .cpg with the
text encoding and a .shx are optional; the .shx is not needed and is ignored).
Names are case-insensitive and the files may sit in a folder. Polygons are
returned as (lon, lat) rings in WGS 84, like the rest of househunter.layers.
"""

from __future__ import annotations

import codecs
import math
import struct
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from househunter.geo import MultiPolygon, bbox, point_in_multipolygon
from househunter.layers import Feature, LayerError
from househunter.project import (
    ProjectionError,
    TransverseMercator,
    check_lat_lon,
    from_prj,
)

Ring = list[tuple[float, float]]
Polygon = list[Ring]

# Largest uncompressed member that is read from the zip (the .shp, .dbf, .prj or .cpg).
MAX_MEMBER_BYTES = 512 * 1024**2

_FILE_CODE = 9994
_VERSION = 1000
_HEADER_SIZE = 100
_NULL = 0
_POLYGON = 5
_POLYGON_Z = 15
_POLYGON_M = 25
_POLYGON_TYPES = (_POLYGON, _POLYGON_Z, _POLYGON_M)
_TYPE_NAMES = {
    1: "Point",
    3: "PolyLine",
    8: "MultiPoint",
    11: "PointZ",
    13: "PolyLineZ",
    18: "MultiPointZ",
    21: "PointM",
    23: "PolyLineM",
    28: "MultiPointM",
    31: "MultiPatch",
}
_DBF_HEADER_SIZE = 32
_DBF_FIELD_SIZE = 32
_DBF_FIELDS_END = 0x0D
_DBF_DELETED = ord("*")


@dataclass(frozen=True)
class _DbfField:
    name: str
    kind: str
    offset: int  # byte offset inside a record, the deletion flag is byte 0
    length: int
    decimals: int


def _unpack(fmt: str, data: bytes, offset: int) -> tuple:
    try:
        return struct.unpack_from(fmt, data, offset)
    except struct.error:
        raise LayerError("shapefile data is truncated") from None


def _unsupported(shape_type: int) -> LayerError:
    name = _TYPE_NAMES.get(shape_type, "unknown")
    return LayerError(f"unsupported shape type {shape_type} ({name}); only polygons are read")


def _file_names(zf: zipfile.ZipFile) -> list[str]:
    names = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        path = PurePosixPath(info.filename)
        if (path.parts and path.parts[0] == "__MACOSX") or path.name.startswith("._"):
            continue  # macOS archive metadata, not data
        names.append(info.filename)
    return names


def _single_shapefile(names: list[str]) -> str:
    shapefiles = [n for n in names if PurePosixPath(n).suffix.lower() == ".shp"]
    if not shapefiles:
        raise LayerError("the zip has no .shp file")
    if len(shapefiles) > 1:
        raise LayerError(f"the zip has {len(shapefiles)} .shp files; expected one")
    return shapefiles[0]


def _companion(names: list[str], shp: str, ext: str) -> str | None:
    """The file with the same stem and folder as the .shp, with extension ext."""
    base = PurePosixPath(shp)
    for name in names:
        path = PurePosixPath(name)
        if (
            path.parent == base.parent
            and path.stem.lower() == base.stem.lower()
            and path.suffix.lower() == ext
        ):
            return name
    return None


def _read_member(zf: zipfile.ZipFile, name: str) -> bytes:
    """The bytes of one member, refused before reading when its declared size is too large."""
    try:
        info = zf.getinfo(name)
        if info.file_size > MAX_MEMBER_BYTES:
            raise LayerError(
                f"{name} is {info.file_size} bytes uncompressed, above the limit of "
                f"{MAX_MEMBER_BYTES} bytes"
            )
        with zf.open(name) as member:
            # One byte more than declared, so that a member larger than it says is caught.
            data = member.read(info.file_size + 1)
    except (
        OSError,
        KeyError,
        zipfile.BadZipFile,
        NotImplementedError,
        RuntimeError,
        zlib.error,
    ) as exc:
        raise LayerError(f"cannot read {name} from the zip: {exc}") from exc
    if len(data) > info.file_size:
        raise LayerError(f"{name} is larger than the size declared in the zip")
    return data


def _read_projection(prj: bytes) -> TransverseMercator | None:
    text = prj.decode("utf-8-sig", errors="replace")
    try:
        return from_prj(text)
    except ProjectionError as exc:
        raise LayerError(f"unsupported .prj: {exc}") from exc


def _parse_record(data: bytes, start: int, stop: int) -> list[Ring] | None:
    """Rings of one record in source coordinates; None for a Null shape."""
    if stop - start < 4:
        raise LayerError("shape record is truncated")
    (shape_type,) = _unpack("<i", data, start)
    if shape_type == _NULL:
        return None
    if shape_type not in _POLYGON_TYPES:
        raise _unsupported(shape_type)
    if stop - start < 44:
        raise LayerError("shape record is truncated")
    # Layout: type (4), box (32), numParts (4), numPoints (4), parts, points.
    num_parts, num_points = _unpack("<ii", data, start + 36)
    if num_parts < 0 or num_points < 0:
        raise LayerError("polygon record has a negative count")
    if num_parts == 0 and num_points > 0:
        raise LayerError("polygon record has points but no parts")
    parts_at = start + 44
    points_at = parts_at + 4 * num_parts
    if points_at + 16 * num_points > stop:
        raise LayerError("shapefile data is truncated")
    parts = _unpack(f"<{num_parts}i", data, parts_at)
    flat = _unpack(f"<{2 * num_points}d", data, points_at)
    if not all(math.isfinite(v) for v in flat):
        raise LayerError("polygon record has a non-finite (NaN or infinite) coordinate")
    points = list(zip(flat[0::2], flat[1::2], strict=True))
    if parts:
        valid = parts[0] == 0 and parts[-1] < num_points
        valid = valid and all(b > a for a, b in zip(parts[:-1], parts[1:], strict=True))
        if not valid:
            raise LayerError("polygon record has invalid ring indexes")
    bounds = [*parts, num_points]
    return [points[a:b] for a, b in zip(bounds[:-1], bounds[1:], strict=True)]


def _parse_shp(data: bytes) -> list[list[Ring] | None]:
    """The records of a .shp, in order; None for each Null shape."""
    if len(data) < _HEADER_SIZE:
        raise LayerError("shapefile header is truncated")
    (file_code,) = _unpack(">i", data, 0)
    if file_code != _FILE_CODE:
        raise LayerError("not a shapefile (bad file code)")
    (length_words,) = _unpack(">i", data, 24)
    (version,) = _unpack("<i", data, 28)
    if version != _VERSION:
        raise LayerError(f"unsupported shapefile version {version}")
    (header_type,) = _unpack("<i", data, 32)
    if header_type not in (_NULL, *_POLYGON_TYPES):
        raise _unsupported(header_type)
    end = length_words * 2
    if end < _HEADER_SIZE or end > len(data):
        raise LayerError("shapefile is truncated (the header declares more data)")

    records: list[list[Ring] | None] = []
    pos = _HEADER_SIZE
    while pos < end:
        if pos + 8 > end:
            raise LayerError("shapefile is truncated (record header)")
        _number, content_words = _unpack(">ii", data, pos)
        start = pos + 8
        stop = start + 2 * content_words
        if content_words < 0 or stop > end:
            raise LayerError("shapefile is truncated (record content)")
        records.append(_parse_record(data, start, stop))
        pos = stop
    return records


def _closed(ring: Ring) -> Ring:
    return ring if ring[0] == ring[-1] else [*ring, ring[0]]


def _signed_area(ring: Ring) -> float:
    """Shoelace area of a closed ring: positive counter-clockwise, negative clockwise."""
    return (
        sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring[:-1], ring[1:], strict=True)) / 2.0
    )


def _box(ring: Ring) -> tuple[float, float, float, float]:
    """(min_x, min_y, max_x, max_y) of a ring's vertices."""
    xs = [x for x, _ in ring]
    ys = [y for _, y in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _assemble(rings: list[Ring]) -> list[Polygon]:
    """Group rings into polygons, in source coordinates.

    Clockwise rings are outer rings and counter-clockwise rings are holes. A hole
    belongs to the smallest outer ring that contains its first vertex. A hole with
    no outer ring around it becomes a polygon of its own. Zero-area and degenerate
    rings are dropped.
    """
    outers: list[tuple[Ring, float]] = []
    holes: list[tuple[Ring, float]] = []
    for raw in rings:
        ring = _closed(raw)
        if len(ring) < 4:
            continue
        area = _signed_area(ring)
        if area == 0.0:
            continue
        if area < 0.0:
            outers.append((ring, -area))
        else:
            holes.append((ring, area))

    # Each outer with its box, so that the point-in-ring test only runs for the
    # outers whose box holds the hole's first vertex.
    boxed = [(*_box(ring), area, ring) for ring, area in outers]
    polygons: list[Polygon] = [[ring] for ring, _ in outers]
    orphans: list[Polygon] = []
    for hole, _ in holes:
        x, y = hole[0]
        owner: int | None = None
        owner_area = math.inf
        for idx, (min_x, min_y, max_x, max_y, area, outer) in enumerate(boxed):
            if area >= owner_area or not (min_x <= x <= max_x and min_y <= y <= max_y):
                continue
            if point_in_multipolygon(y, x, [[outer]]):
                owner = idx
                owner_area = area
        if owner is None:
            orphans.append([hole])
        else:
            polygons[owner].append(hole)
    return polygons + orphans


def _to_lon_lat(
    polygons: list[Polygon], projection: TransverseMercator | None, context: str
) -> MultiPolygon:
    """Every vertex in (lon, lat); LayerError naming context if one cannot be converted."""

    def convert(x: float, y: float) -> tuple[float, float]:
        try:
            if projection is None:
                lat, lon = check_lat_lon(y, x)  # geographic: x is lon, y is lat
            else:
                lat, lon = projection.inverse(x, y)
        except ProjectionError as exc:
            raise LayerError(f"{context}: {exc}") from exc
        return lon, lat

    return [[[convert(x, y) for x, y in ring] for ring in polygon] for polygon in polygons]


def _codec_name(cpg: bytes | None) -> str:
    if cpg is None:
        return "latin-1"
    label = cpg.decode("utf-8-sig", errors="replace").strip().strip("\x00")
    if label.isdigit():
        label = f"cp{label}"
    try:
        info = codecs.lookup(label)
    except (LookupError, ValueError, TypeError):
        raise LayerError(f"unknown text encoding in .cpg: {label!r}") from None
    # Codecs such as rot13, base64 or hex are not text encodings; they cannot decode .dbf text.
    if not getattr(info, "_is_text_encoding", True):
        raise LayerError(f"the .cpg names {label!r}, which is not a text encoding")
    return info.name


def _parse_dbf(data: bytes) -> tuple[list[_DbfField], list[bytes]]:
    """Field descriptors and the raw bytes of each record (deletion flag included)."""
    if len(data) < _DBF_HEADER_SIZE:
        raise LayerError(".dbf header is truncated")
    (count,) = _unpack("<I", data, 4)
    (header_size,) = _unpack("<H", data, 8)
    (record_size,) = _unpack("<H", data, 10)
    fields: list[_DbfField] = []
    offset = 1
    pos = _DBF_HEADER_SIZE
    while True:
        if pos >= len(data):
            raise LayerError(".dbf field list is not terminated")
        if data[pos] == _DBF_FIELDS_END:
            break
        desc = data[pos : pos + _DBF_FIELD_SIZE]
        if len(desc) < _DBF_FIELD_SIZE:
            raise LayerError(".dbf field list is truncated")
        name = desc[:11].split(b"\x00", 1)[0].decode("latin-1")
        fields.append(_DbfField(name, chr(desc[11]), offset, desc[16], desc[17]))
        offset += desc[16]
        pos += _DBF_FIELD_SIZE
    # The header ends after the terminator; some writers pad it, up to the file size.
    fields_end = pos + 1
    if header_size < fields_end or header_size > len(data):
        raise LayerError(f".dbf header length {header_size} does not match its fields")
    if record_size != offset:
        raise LayerError(f".dbf record length {record_size} is not the sum of its fields")
    if header_size + count * record_size > len(data):
        raise LayerError(".dbf is truncated")

    records = []
    for i in range(count):
        start = header_size + i * record_size
        records.append(data[start : start + record_size])
    return fields, records


def _dbf_number(field: _DbfField, text: str) -> int | float:
    if field.decimals == 0:
        try:
            return int(text)
        except ValueError:
            pass
    try:
        number = float(text)
    except ValueError:
        raise LayerError(f"field {field.name!r}: bad number {text!r}") from None
    if not math.isfinite(number):
        raise LayerError(f"field {field.name!r}: bad number {text!r}")
    if field.decimals == 0 and number.is_integer():
        return int(number)
    return number


def _dbf_value(field: _DbfField, raw: bytes, codec: str) -> object:
    if field.kind == "C":
        try:
            return raw.decode(codec).strip(" \x00")
        except UnicodeDecodeError as exc:
            raise LayerError(f"field {field.name!r} is not valid {codec} text") from exc
    text = raw.decode("latin-1").strip(" \x00")
    if field.kind in ("N", "F"):
        return _dbf_number(field, text) if text else None
    if field.kind == "D":
        return text or None
    if field.kind == "L":
        return {"T": True, "Y": True, "F": False, "N": False}.get(text.upper())
    return text


def _wanted_fields(
    fields: list[_DbfField], name_field: str | None, attributes: tuple[str, ...]
) -> list[tuple[str, _DbfField]]:
    """(key, field) for the name field and the requested columns, in that order."""
    by_name = {field.name.upper(): field for field in fields}
    keys = list(dict.fromkeys(([] if name_field is None else [name_field]) + list(attributes)))
    wanted = []
    for key in keys:
        field = by_name.get(key.upper())
        if field is None:
            raise LayerError(f"the .dbf has no column {key!r}")
        wanted.append((key, field))
    return wanted


def read_shapefile_zip(
    path: str | Path, name_field: str | None = None, attributes: tuple[str, ...] = ()
) -> list[Feature]:
    """Every polygon of the shapefile in a zip, in file order.

    Only name_field and the requested attribute columns are kept. Records marked
    as deleted in the .dbf are skipped together with their shape, and so are Null
    shapes and shapes with no polygon. Raises LayerError for a missing or
    unsupported file, a shape type other than polygons, truncated data, or
    records and shapes that do not match one to one.
    """
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise LayerError(f"cannot open {path}: {exc}") from exc

    with zf:
        names = _file_names(zf)
        shp = _single_shapefile(names)
        prj = _companion(names, shp, ".prj")
        dbf = _companion(names, shp, ".dbf")
        cpg = _companion(names, shp, ".cpg")
        if prj is None:
            raise LayerError(f"{shp} has no .prj file")
        if dbf is None:
            raise LayerError(f"{shp} has no .dbf file")
        projection = _read_projection(_read_member(zf, prj))
        codec = _codec_name(None if cpg is None else _read_member(zf, cpg))
        fields, records = _parse_dbf(_read_member(zf, dbf))
        shapes = _parse_shp(_read_member(zf, shp))

    wanted = _wanted_fields(fields, name_field, attributes)
    if len(shapes) != len(records):
        raise LayerError(f"{shp} has {len(shapes)} shapes but the .dbf has {len(records)} records")

    features: list[Feature] = []
    for rings, record in zip(shapes, records, strict=True):
        if record[0] == _DBF_DELETED or rings is None:
            continue
        polygons = _to_lon_lat(_assemble(rings), projection, f"{shp} in {path}")
        if not polygons:
            continue
        values = {
            key: _dbf_value(field, record[field.offset : field.offset + field.length], codec)
            for key, field in wanted
        }
        features.append(Feature(attributes=values, polygons=polygons, box=bbox(polygons)))
    return features


def group_by_name(features: Iterable[Feature], name_field: str) -> dict[str, Feature]:
    """Join features that share a name into one feature, keyed by name.

    The polygons of the joined features are concatenated and the box covers all
    of them; the attributes come from the first feature. Features without a name
    (None or empty) are skipped. Names are compared as given.
    """
    grouped: dict[str, Feature] = {}
    polygons: dict[str, MultiPolygon] = {}
    for feature in features:
        name = feature.attributes.get(name_field)
        if name is None or name == "":
            continue
        key = str(name)
        if key not in grouped:
            grouped[key] = feature
            polygons[key] = list(feature.polygons)
        else:
            polygons[key].extend(feature.polygons)
    return {
        key: Feature(
            attributes=grouped[key].attributes,
            polygons=polygons[key],
            box=bbox(polygons[key]),
        )
        for key in grouped
    }
