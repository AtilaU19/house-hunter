"""Flood maps as light shapes, to draw on a screen.

The layers have hundreds of thousands of vertices. For drawing, small patches are
left out and outlines are simplified; every measurement keeps using the full layer.
"""

from __future__ import annotations

from pathlib import Path

from househunter.config import Region
from househunter.geo import Ring, meters_per_degree
from househunter.layers import read_layer

MIN_PATCH_M2 = 2_500.0
TOLERANCE_M = 12.0


def _area(ring: Ring) -> float:
    ends = [*ring[1:], *ring[:1]]
    return abs(sum(ax * by - bx * ay for (ax, ay), (bx, by) in zip(ring, ends, strict=True))) / 2


def _simplify(ring: Ring, tolerance: float) -> Ring:
    """Douglas-Peucker: drop the vertices closer than the tolerance to the outline left."""
    keep = {0, len(ring) - 1}
    pending = [(0, len(ring) - 1)]
    while pending:
        first, last = pending.pop()
        (ax, ay), (bx, by) = ring[first], ring[last]
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        worst, at = tolerance * tolerance, None
        for i in range(first + 1, last):
            px, py = ring[i][0] - ax, ring[i][1] - ay
            t = max(0.0, min(1.0, (px * dx + py * dy) / length)) if length else 0.0
            off = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if off > worst:
                worst, at = off, i
        if at is not None:
            keep.add(at)
            pending += [(first, at), (at, last)]
    return [ring[i] for i in sorted(keep)]


def flood_shape(region: Region, path: Path, layer: str) -> list[list[list[tuple[float, float]]]]:
    """Polygons of a flood map that touch the region, as rings of (lat, lon): the first
    is the outline and the others are holes."""
    south, west, north, east = region.bbox
    per_lat, per_lon = meters_per_degree((south + north) / 2)
    shapes = []
    for feature in read_layer(path, str(region.flood_dataset["layers"][layer])):
        low_lat, low_lon, high_lat, high_lon = feature.box
        if high_lat < south or low_lat > north or high_lon < west or low_lon > east:
            continue
        for polygon in feature.polygons:
            rings = [[(x * per_lon, y * per_lat) for x, y in ring] for ring in polygon]
            if not rings or _area(rings[0]) < MIN_PATCH_M2:
                continue
            light = [_simplify(r, TOLERANCE_M) for r in rings if _area(r) >= MIN_PATCH_M2]
            drawn = [
                [(round(y / per_lat, 5), round(x / per_lon, 5)) for x, y in ring]
                for ring in light
                if len(ring) > 3  # closed: three corners and the first one again
            ]
            if drawn and len(light[0]) > 3:
                shapes.append(drawn)
    return shapes
