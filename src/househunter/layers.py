"""Feature layers read from GeoPackage files, with a grid index for point queries.

Layers are opened read-only. Every vertex is converted to (lon, lat) in WGS 84
through househunter.project, and geometry parsing and point/polygon math come
from househunter.geo. Standard library only.
"""

from __future__ import annotations

import logging
import math
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from househunter.geo import (
    EARTH_RADIUS_M,
    GeometryError,
    MultiPolygon,
    as_multipolygon,
    bbox,
    distance_to_multipolygon_m,
    gpkg_srs_id,
    meters_per_degree,
    parse_gpkg_geometry,
    point_in_multipolygon,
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
_M_PER_DEGREE = EARTH_RADIUS_M * math.pi / 180.0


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


def _ring_cells(ci: int, cj: int, r: int) -> Iterator[tuple[int, int]]:
    """Grid cells at Chebyshev distance exactly r from (ci, cj)."""
    if r == 0:
        yield ci, cj
        return
    for dj in range(-r, r + 1):
        yield ci - r, cj + dj
        yield ci + r, cj + dj
    for di in range(-r + 1, r):
        yield ci + di, cj - r
        yield ci + di, cj + r


class LayerIndex:
    """Uniform grid over the boxes of a list of features."""

    def __init__(self, features: Iterable[Feature]) -> None:
        self._features = list(features)
        self._cells: dict[tuple[int, int], list[int]] = {}
        self._cell = _MIN_CELL_DEG
        self._first: tuple[int, int] = (0, 0)
        self._last: tuple[int, int] = (0, 0)
        # Features too big for the grid: checked on every query instead of per cell.
        self._large: list[int] = []
        if not self._features:
            return

        min_lat = min(f.box[0] for f in self._features)
        min_lon = min(f.box[1] for f in self._features)
        max_lat = max(f.box[2] for f in self._features)
        max_lon = max(f.box[3] for f in self._features)
        extent = max(max_lat - min_lat, max_lon - min_lon)
        self._cell = max(_MIN_CELL_DEG, extent / _MAX_CELLS_PER_AXIS)
        self._first = self._cell_of(min_lat, min_lon)
        self._last = self._cell_of(max_lat, max_lon)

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

    def containing(self, lat: float, lon: float) -> list[Feature]:
        """Features whose polygons contain the point, in feature order."""
        found: list[Feature] = []
        candidates = self._cells.get(self._cell_of(lat, lon), ())
        if self._large:
            candidates = sorted({*candidates, *self._large})
        for idx in candidates:
            feature = self._features[idx]
            min_lat, min_lon, max_lat, max_lon = feature.box
            if (
                min_lat <= lat <= max_lat
                and min_lon <= lon <= max_lon
                and point_in_multipolygon(lat, lon, feature.polygons)
            ):
                found.append(feature)
        return found

    def _gap_m(self, lat: float, lon: float, ci: int, cj: int, r: int) -> float:
        """Meters from the point to the edge of the searched square of cells ci±r, cj±r.

        Any feature not yet searched has all its vertices outside that square, so
        its distance is at least this gap.
        """
        lat_lo = (ci - r) * self._cell
        lat_hi = (ci + r + 1) * self._cell
        lon_lo = (cj - r) * self._cell
        lon_hi = (cj + r + 1) * self._cell
        # The same scales as geo.distance_to_multipolygon_m, so this stays a
        # lower bound of the distances it is compared with.
        per_lat, per_lon = meters_per_degree(lat)
        gap_lat = min(lat - lat_lo, lat_hi - lat) * per_lat
        gap_lon = min(lon - lon_lo, lon_hi - lon) * per_lon
        return min(gap_lat, gap_lon) * (1.0 - 1e-9)

    def nearest_distance_m(
        self, lat: float, lon: float, max_m: float | None = None
    ) -> float | None:
        """Meters from the point to the nearest feature (0.0 inside one).

        Searches the grid in growing rings around the point and stops once no
        unsearched feature can be closer. With max_m, returns None when nothing
        lies within max_m. Returns None for an empty index.
        """
        if not self._features:
            return None
        ci, cj = self._cell_of(lat, lon)
        seen: set[int] = set()
        best = math.inf
        for idx in self._large:
            seen.add(idx)
            best = min(best, distance_to_multipolygon_m(lat, lon, self._features[idx].polygons))
        r = 0
        while True:
            for cell in _ring_cells(ci, cj, r):
                for idx in self._cells.get(cell, ()):
                    if idx in seen:
                        continue
                    seen.add(idx)
                    d = distance_to_multipolygon_m(lat, lon, self._features[idx].polygons)
                    if d < best:
                        best = d
            covered = (
                ci - r <= self._first[0]
                and ci + r >= self._last[0]
                and cj - r <= self._first[1]
                and cj + r >= self._last[1]
            )
            if covered:
                break
            gap = self._gap_m(lat, lon, ci, cj, r)
            if best <= gap:
                break
            if max_m is not None and gap > max_m:
                break
            r += 1
        if math.isinf(best) or (max_m is not None and best > max_m):
            return None
        return best
