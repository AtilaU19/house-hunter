"""Flood maps made light for the screen."""

from __future__ import annotations

from pathlib import Path

from househunter import shapes
from househunter.config import load_region
from househunter.layers import Feature

REGIONS = Path(__file__).resolve().parents[1] / "config" / "regions"


def square(lat, lon, size, steps=1):
    side = [i / steps for i in range(steps)]
    ring = [(lon + size * s, lat) for s in side] + [(lon + size, lat + size * s) for s in side]
    ring += [(lon + size * (1 - s), lat + size) for s in side]
    ring += [(lon, lat + size * (1 - s)) for s in side]
    return [*ring, ring[0]]


def feature(*rings):
    lats, lons = [y for _, y in rings[0]], [x for x, _ in rings[0]]
    return Feature({}, [list(rings)], (min(lats), min(lons), max(lats), max(lons)))


def test_shapes_keep_outlines_and_holes_and_drop_what_is_too_small(monkeypatch):
    region = load_region(REGIONS / "porto_alegre.yaml", [])
    asked = []
    features = [
        feature(square(-30.1, -51.2, 0.01, steps=50), square(-30.097, -51.197, 0.002)),
        feature(square(-30.05, -51.2, 0.0001)),  # about 10 m wide
        feature(square(-28.0, -51.2, 0.01)),  # another city
    ]
    monkeypatch.setattr(shapes, "read_layer", lambda p, table: asked.append(table) or features)
    (drawn,) = shapes.flood_shape(region, Path("x.gpkg"), "observed_2024")
    assert asked == [region.flood_dataset["layers"]["observed_2024"]]
    outline, hole = drawn
    assert len(outline) == 5 and len(hole) == 5  # the points along each side are gone
    assert outline[0] == outline[-1] == (-30.1, -51.2)  # (lat, lon), as Leaflet takes them
    assert {(-30.09, -51.19), (-30.1, -51.19), (-30.09, -51.2)} <= set(outline)
