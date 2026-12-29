"""Feature layers read from GeoPackage files, with an index for point queries.

Layers are opened read-only; keep_layers replaces a file by a smaller one. Every
vertex is converted to (lon, lat) in WGS 84 through househunter.project, and
geometry parsing and point/polygon math come from househunter.geo. Standard
library only.
"""

from __future__ import annotations

import logging
import math
import os
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from househunter.geo import (
    EDGE_EPS,
    Edge,
    GeometryError,
    MultiPolygon,
    as_multipolygon,
    bbox,
    gpkg_srs_id,
    meters_per_degree,
    parse_gpkg_geometry,
    place_among_edges,
    ring_edges,
)
from househunter.project import ProjectionError, to_lat_lon, utm_zone_of

logger = logging.getLogger(__name__)

Box = tuple[float, float, float, float]

# Smallest grid cell, in degrees (about 1.1 km of latitude).
_MIN_CELL_DEG = 0.01
# Upper bound on cells per axis, so a wide extent does not produce a huge grid.
_MAX_CELLS_PER_AXIS = 1000
# A feature whose box covers more grid cells than this is kept in a separate list
# instead of being inserted cell by cell.
MAX_CELLS_PER_FEATURE = 4096
# The same for the edges, of which a layer has many more (about 220 m of latitude).
_EDGE_CELL_DEG = 0.002


class LayerError(ValueError):
    """A file or layer that cannot be listed or read."""


@dataclass(frozen=True)
class Feature:
    attributes: dict[str, object]
    polygons: MultiPolygon  # (lon, lat) vertices in WGS 84
    box: Box  # (min_lat, min_lon, max_lat, max_lon)


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _connect(path: str | Path) -> sqlite3.Connection:
    # Percent-encode the path so that characters such as "?" or "#" are not read as URI syntax.
    uri = f"{Path(path).absolute().as_uri()}?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise LayerError(f"cannot open {path}: {exc}") from exc


def _check_geopackage(conn: sqlite3.Connection, path: str | Path) -> None:
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"gpkg_contents", "gpkg_geometry_columns"} <= names:
        raise LayerError(f"{path} is not a GeoPackage (gpkg tables missing)")


def list_layers(path: str | Path) -> list[str]:
    """Names of the feature tables in a GeoPackage, sorted."""
    try:
        with closing(_connect(path)) as conn:
            _check_geopackage(conn, path)
            rows = conn.execute(
                "SELECT table_name FROM gpkg_contents WHERE data_type = 'features' "
                "ORDER BY table_name"
            ).fetchall()
    except sqlite3.Error as exc:
        raise LayerError(f"cannot read {path}: {exc}") from exc
    return [row[0] for row in rows]


# What makes a file a GeoPackage, besides its feature tables.
_CORE_TABLES = ("gpkg_spatial_ref_sys", "gpkg_contents", "gpkg_geometry_columns")


def keep_layers(path: Path, tables: Iterable[str]) -> bool:
    """Leave only these feature tables in a GeoPackage, with every row and column. A
    file of dozens of layers becomes one of the few in use, without the spatial indexes,
    styles and metadata, which nothing here reads. False when there is nothing else in
    it. The file is replaced only by a finished one, so an error leaves it as it was."""
    present, wanted = set(list_layers(path)), set(tables)
    kept = sorted(present & wanted)
    if not kept or kept == sorted(present):
        return False
    draft = path.with_name(f"{path.stem}.less{path.suffix}")
    names = ", ".join("?" * len(kept))
    try:
        draft.unlink(missing_ok=True)
        with closing(sqlite3.connect(draft.absolute().as_uri(), uri=True)) as conn:
            conn.execute("ATTACH ? AS whole", (f"{path.absolute().as_uri()}?mode=ro",))
            for pragma in ("application_id", "user_version"):
                (value,) = conn.execute(f"PRAGMA whole.{pragma}").fetchone()
                conn.execute(f"PRAGMA main.{pragma} = {int(value)}")
            with conn:
                for table in (*_CORE_TABLES, *kept):
                    (sql,) = conn.execute(
                        "SELECT sql FROM whole.sqlite_master WHERE type = 'table' AND name = ?",
                        (table,),
                    ).fetchone()
                    conn.execute(sql)
                    only, values = "", []
                    if table in _CORE_TABLES[1:]:  # they have one row per layer
                        only, values = f" WHERE table_name IN ({names})", kept
                    name = _quote(table)
                    conn.execute(
                        f"INSERT INTO main.{name} SELECT * FROM whole.{name}{only}", values
                    )
        if list_layers(draft) != kept:
            raise LayerError(f"the smaller copy of {path} is not complete")
        os.replace(draft, path)
    except (sqlite3.Error, TypeError) as exc:  # TypeError: a core table is missing
        raise LayerError(f"cannot make a smaller copy of {path}: {exc}") from exc
    finally:
        draft.unlink(missing_ok=True)
    return True


def _lon_lat(x: float, y: float, srs_id: int) -> tuple[float, float]:
    lat, lon = to_lat_lon(x, y, srs_id)
    return lon, lat


def _to_wgs84(mp: MultiPolygon, srs_id: int) -> MultiPolygon:
    """Every vertex in (lon, lat); ProjectionError if one cannot be converted."""
    return [[[_lon_lat(x, y, srs_id) for x, y in ring] for ring in polygon] for polygon in mp]


def read_layer(path: str | Path, table: str, attributes: tuple[str, ...] = ()) -> list[Feature]:
    """Every areal feature of a feature table, in rowid order.

    Points and lines are skipped, and empty geometries too; the skip counts are
    logged. Only the requested attribute columns are returned.
    """
    try:
        with closing(_connect(path)) as conn:
            _check_geopackage(conn, path)
            row = conn.execute(
                "SELECT data_type FROM gpkg_contents WHERE table_name = ?", (table,)
            ).fetchone()
            if row is None or row[0] != "features":
                raise LayerError(f"{table!r} is not a feature table in {path}")
            geom = conn.execute(
                "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?",
                (table,),
            ).fetchone()
            if geom is None:
                raise LayerError(f"{table!r} has no geometry column")
            geom_column, srs_id = geom
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({_quote(table)})")]
            if geom_column not in columns:
                raise LayerError(f"{table!r} has no column {geom_column!r}")
            for name in attributes:
                if name not in columns:
                    raise LayerError(f"{table!r} has no column {name!r}")
            select = ", ".join(_quote(c) for c in (geom_column, *attributes))
            rows = conn.execute(
                f"SELECT rowid, {select} FROM {_quote(table)} ORDER BY rowid"
            ).fetchall()
    except sqlite3.Error as exc:
        raise LayerError(f"cannot read {table!r} from {path}: {exc}") from exc

    try:
        utm_zone_of(srs_id)  # raises for an unsupported srs, before any vertex is converted
    except ProjectionError as exc:
        raise LayerError(f"{table!r}: {exc}") from exc

    features: list[Feature] = []
    skipped_empty = 0
    skipped_not_areal = 0
    for rowid, blob, *values in rows:
        if blob is None:
            skipped_empty += 1
            continue
        try:
            blob_srs = gpkg_srs_id(blob)
            parsed = parse_gpkg_geometry(blob)
        except GeometryError as exc:
            raise LayerError(f"{table!r} rowid {rowid}: bad geometry: {exc}") from exc
        if blob_srs not in (0, -1, srs_id):
            raise LayerError(
                f"{table!r} rowid {rowid}: the geometry says srs_id {blob_srs}, "
                f"but the table says {srs_id}"
            )
        if parsed is None:
            skipped_empty += 1
            continue
        kind, coords = parsed
        mp = as_multipolygon(kind, coords)
        if mp is None:
            skipped_not_areal += 1
            continue
        try:
            mp = _to_wgs84(mp, srs_id)
        except ProjectionError as exc:
            raise LayerError(f"{table!r} rowid {rowid} in {path}: {exc}") from exc
        mp = [polygon for polygon in mp if polygon and polygon[0]]
        if not mp:
            skipped_empty += 1
            continue
        features.append(
            Feature(
                attributes=dict(zip(attributes, values, strict=True)), polygons=mp, box=bbox(mp)
            )
        )

    logger.info(
        "%s/%s: %d areal features, skipped %d empty and %d non-areal",
        path,
        table,
        len(features),
        skipped_empty,
        skipped_not_areal,
    )
    return features


class _Rows:
    """The edges of one feature by rows of latitude, to tell whether it holds a point
    from the edges at the point's height. The answer of geo.point_in_multipolygon."""

    def __init__(self, polygons: MultiPolygon) -> None:
        # row -> (polygon, ring) -> the edges of that ring that reach the row
        self._rows: dict[int, dict[tuple[int, int], list[Edge]]] = {}
        reach = 2 * EDGE_EPS  # an edge this close still counts as holding the point
        for p, polygon in enumerate(polygons):
            if not polygon or not polygon[0]:
                continue
            for r, ring in enumerate(polygon):
                for edge in ring_edges(ring):
                    ay, by = edge[0][1], edge[1][1]
                    low, high = (ay, by) if ay < by else (by, ay)
                    first = math.floor((low - reach) / _EDGE_CELL_DEG)
                    last = math.floor((high + reach) / _EDGE_CELL_DEG)
                    for row in range(first, last + 1):
                        self._rows.setdefault(row, {}).setdefault((p, r), []).append(edge)

    def hold(self, lat: float, lon: float) -> bool:
        inside: set[int] = set()
        in_hole: set[int] = set()
        for (p, r), edges in self._rows.get(math.floor(lat / _EDGE_CELL_DEG), {}).items():
            on_edge, within = place_among_edges(lon, lat, edges)
            if on_edge:
                return True
            if within:
                (in_hole if r else inside).add(p)
        return bool(inside - in_hole)


class _EdgeGrid:
    """Every edge of a layer in the cells it crosses, to find the nearest one."""

    def __init__(self, features: list[Feature]) -> None:
        south = min(f.box[0] for f in features)
        west = min(f.box[1] for f in features)
        north = max(f.box[2] for f in features)
        east = max(f.box[3] for f in features)
        extent = max(north - south, east - west)
        self._cell = max(_EDGE_CELL_DEG, extent / _MAX_CELLS_PER_AXIS)
        self._first = self._cell_of(south, west)
        self._last = self._cell_of(north, east)
        self._cells: dict[tuple[int, int], list[Edge]] = {}
        for feature in features:
            for polygon in feature.polygons:
                for ring in polygon:
                    for edge in ring_edges(ring):
                        self._add(edge)

    def _cell_of(self, lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / self._cell), math.floor(lon / self._cell)

    def _add(self, edge: Edge) -> None:
        (ax, ay), (bx, by) = edge
        i0, j0 = self._cell_of(ay, ax)
        i1, j1 = self._cell_of(by, bx)
        if i0 == i1 and j0 == j1:
            self._cells.setdefault((i0, j0), []).append(edge)
            return
        if i0 > i1:
            (ax, ay), (bx, by), i0, i1 = (bx, by), (ax, ay), i1, i0
        left, right = min(ax, bx), max(ax, bx)
        for i in range(i0, i1 + 1):
            # The stretch of the edge inside this row, and the columns it crosses.
            x0, x1 = ax, bx
            if i0 != i1:
                slope = (bx - ax) / (by - ay)
                x0 = ax if i == i0 else ax + (i * self._cell - ay) * slope
                x1 = bx if i == i1 else ax + ((i + 1) * self._cell - ay) * slope
            low = max(left, min(x0, x1) - EDGE_EPS)
            high = min(right, max(x0, x1) + EDGE_EPS)
            for j in range(math.floor(low / self._cell), math.floor(high / self._cell) + 1):
                self._cells.setdefault((i, j), []).append(edge)

    def _around(self, ci: int, cj: int, r: int) -> Iterator[tuple[int, int]]:
        """Cells of the layer's extent at Chebyshev distance exactly r from (ci, cj)."""
        (i0, j0), (i1, j1) = self._first, self._last
        for i in {ci - r, ci + r}:
            if i0 <= i <= i1:
                for j in range(max(cj - r, j0), min(cj + r, j1) + 1):
                    yield i, j
        for j in {cj - r, cj + r}:
            if j0 <= j <= j1:
                for i in range(max(ci - r + 1, i0), min(ci + r - 1, i1) + 1):
                    yield i, j

    def nearest_m(self, lat: float, lon: float, max_m: float) -> float:
        """Meters to the nearest edge, on the same plane as
        geo.distance_to_multipolygon_m; inf when none is within max_m.

        Searches in growing rings of cells and stops once no edge left can be closer:
        what was not searched is outside the square of cells ci±r, cj±r."""
        per_lat, per_lon = meters_per_degree(lat)
        ci, cj = self._cell_of(lat, lon)
        (i0, j0), (i1, j1) = self._first, self._last
        r = max(0, i0 - ci, ci - i1, j0 - cj, cj - j1)
        best = math.inf  # squared
        while True:
            for cell in self._around(ci, cj, r):
                for (ax, ay), (bx, by) in self._cells.get(cell, ()):
                    x, y = (ax - lon) * per_lon, (ay - lat) * per_lat
                    dx, dy = (bx - lon) * per_lon - x, (by - lat) * per_lat - y
                    length = dx * dx + dy * dy
                    if length:
                        t = -(x * dx + y * dy) / length
                        if t >= 1.0:
                            x, y = x + dx, y + dy
                        elif t > 0.0:
                            x, y = x + t * dx, y + t * dy
                    d = x * x + y * y
                    if d < best:
                        best = d
            if ci - r <= i0 and ci + r >= i1 and cj - r <= j0 and cj + r >= j1:
                break
            gap_lat = min(lat - (ci - r) * self._cell, (ci + r + 1) * self._cell - lat)
            gap_lon = min(lon - (cj - r) * self._cell, (cj + r + 1) * self._cell - lon)
            gap = min(gap_lat * per_lat, gap_lon * per_lon) * (1.0 - 1e-9)
            if best <= gap * gap or gap > max_m:
                break
            r += 1
        distance = math.sqrt(best)
        return distance if distance <= max_m else math.inf


class LayerIndex:
    """Which features of a layer hold a point, and how far the nearest one is.

    A grid over the boxes of the features finds the ones a point may be in. What
    depends on the edges is made at the first question that needs it."""

    def __init__(self, features: Iterable[Feature]) -> None:
        self._features = list(features)
        self._cells: dict[tuple[int, int], list[int]] = {}
        self._cell = _MIN_CELL_DEG
        # Features too big for the grid: checked on every query instead of per cell.
        self._large: list[int] = []
        self._rows: dict[int, _Rows] = {}
        self._edges: _EdgeGrid | None = None
        if not self._features:
            return

        min_lat = min(f.box[0] for f in self._features)
        min_lon = min(f.box[1] for f in self._features)
        max_lat = max(f.box[2] for f in self._features)
        max_lon = max(f.box[3] for f in self._features)
        extent = max(max_lat - min_lat, max_lon - min_lon)
        self._cell = max(_MIN_CELL_DEG, extent / _MAX_CELLS_PER_AXIS)

        for idx, feature in enumerate(self._features):
            i0, j0 = self._cell_of(feature.box[0], feature.box[1])
            i1, j1 = self._cell_of(feature.box[2], feature.box[3])
            if (i1 - i0 + 1) * (j1 - j0 + 1) > MAX_CELLS_PER_FEATURE:
                self._large.append(idx)
                continue
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    self._cells.setdefault((i, j), []).append(idx)

    def __len__(self) -> int:
        return len(self._features)

    def _cell_of(self, lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / self._cell), math.floor(lon / self._cell)

    def _holds(self, idx: int, lat: float, lon: float) -> bool:
        min_lat, min_lon, max_lat, max_lon = self._features[idx].box
        if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            return False
        if idx not in self._rows:
            self._rows[idx] = _Rows(self._features[idx].polygons)
        return self._rows[idx].hold(lat, lon)

    def containing(self, lat: float, lon: float) -> list[Feature]:
        """Features whose polygons contain the point, in feature order."""
        candidates = self._cells.get(self._cell_of(lat, lon), ())
        if self._large:
            candidates = sorted({*candidates, *self._large})
        return [self._features[idx] for idx in candidates if self._holds(idx, lat, lon)]

    def nearest_distance_m(
        self, lat: float, lon: float, max_m: float | None = None
    ) -> float | None:
        """Meters from the point to the nearest feature (0.0 inside one). With max_m,
        None when nothing lies within max_m. None for an empty index."""
        if not self._features:
            return None
        if self.containing(lat, lon):
            return 0.0
        if self._edges is None:
            self._edges = _EdgeGrid(self._features)
        distance = self._edges.nearest_m(lat, lon, math.inf if max_m is None else max_m)
        return None if math.isinf(distance) else distance
