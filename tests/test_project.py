from __future__ import annotations

import math
import random

import pytest

from househunter.project import (
    ProjectionError,
    TransverseMercator,
    from_utm,
    to_lat_lon,
    to_utm,
    utm_zone_of,
)


def haversine(lat1, lon1, lat2, lon2):
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def test_central_meridian_and_equator():
    # On the central meridian of zone 22 (-51°) at the equator: E = 500 km, N = 10,000 km (south).
    x, y = to_utm(0.0, -51.0, 22, True)
    assert x == pytest.approx(500000.0, abs=1e-6) and y == pytest.approx(10000000.0, abs=1e-6)


def test_known_scale_on_the_central_meridian():
    # One degree of latitude on the central meridian near 30°S is about 110.85 km,
    # scaled by k0 = 0.9996.
    _, y1 = to_utm(-30.0, -51.0, 22, True)
    _, y2 = to_utm(-31.0, -51.0, 22, True)
    assert (y1 - y2) == pytest.approx(110852.4 * 0.9996, rel=2e-4)


def test_round_trip_inside_the_zone():
    rnd = random.Random(7)
    for _ in range(500):
        lat, lon = rnd.uniform(-34, -27), rnd.uniform(-54, -48)
        back = from_utm(*to_utm(lat, lon, 22, True), 22, True)
        assert back[0] == pytest.approx(lat, abs=1e-7) and back[1] == pytest.approx(lon, abs=1e-7)


def test_projected_distances_match_the_ellipsoid():
    # Within a few km, the UTM distance divided by the local scale matches haversine
    # (a sphere) to well under 0.5%.
    a, b = (-30.03, -51.20), (-30.06, -51.17)
    xa, ya = to_utm(*a, 22, True)
    xb, yb = to_utm(*b, 22, True)
    assert math.hypot(xa - xb, ya - yb) == pytest.approx(haversine(*a, *b), rel=5e-3)


def test_zones_and_layers():
    assert utm_zone_of(4326) is None and utm_zone_of(4674) is None
    assert utm_zone_of(31982) == (22, True) and utm_zone_of(32722) == (22, True)
    assert utm_zone_of(32633) == (33, False)
    with pytest.raises(ProjectionError):
        utm_zone_of(3857)
    assert to_lat_lon(-51.2, -30.0, 4326) == (-30.0, -51.2)
    lat, lon = to_lat_lon(*to_utm(-30.0, -51.2, 22, True), 31982)
    assert lat == pytest.approx(-30.0) and lon == pytest.approx(-51.2)


TM_POA = (
    'PROJCS["TM-POA",GEOGCS["GCS_SIRGAS_2000",DATUM["D_SIRGAS_2000",'
    'SPHEROID["GRS_1980",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
    'UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
    'PARAMETER["False_Easting",300000.0],PARAMETER["False_Northing",5000000.0],'
    'PARAMETER["Central_Meridian",-51.0],PARAMETER["Scale_Factor",0.999995],'
    'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
)


def test_prj_local_transverse_mercator():
    from househunter.project import from_prj

    tm = from_prj(TM_POA)
    assert (tm.central_meridian, tm.scale, tm.false_easting, tm.false_northing) == (
        -51.0,
        0.999995,
        300000.0,
        5000000.0,
    )
    x, y = tm.forward(-30.03, -51.2)
    assert 270000 < x < 300000 and 1650000 < y < 1690000  # the published layer's extent
    lat, lon = tm.inverse(x, y)
    assert lat == pytest.approx(-30.03, abs=1e-7) and lon == pytest.approx(-51.2, abs=1e-7)


def test_prj_geographic_and_unsupported():
    from househunter.project import from_prj

    assert from_prj('GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984"]]') is None
    with pytest.raises(ProjectionError):
        from_prj('PROJCS["x",GEOGCS["y",DATUM["D_SIRGAS_2000"]],PROJECTION["Lambert"]]')
    with pytest.raises(ProjectionError):
        from_prj("nonsense")


def test_prj_in_feet_or_another_datum_is_refused():
    from househunter.project import from_prj

    feet = TM_POA.replace('UNIT["Meter",1.0]', 'UNIT["Foot_US",0.3048006096]')
    with pytest.raises(ProjectionError, match="meters"):
        from_prj(feet)
    other = TM_POA.replace(
        'DATUM["D_SIRGAS_2000",SPHEROID["GRS_1980",6378137.0,298.257222101]]',
        'DATUM["D_South_American_1969",SPHEROID["GRS_1967",6378160.0,298.25]]',
    ).replace('PROJCS["TM-POA"', 'PROJCS["WGS84-looking name"')
    with pytest.raises(ProjectionError, match="datum"):
        from_prj(other)


@pytest.mark.parametrize(
    "old, new",
    [
        ('PARAMETER["Central_Meridian",-51.0]', 'PARAMETER["Central_Meridian",1.2.3]'),
        ('PARAMETER["Scale_Factor",0.999995]', 'PARAMETER["Scale_Factor",1.2.3]'),
        ('PARAMETER["Scale_Factor",0.999995]', 'PARAMETER["Scale_Factor",0]'),
        ('PARAMETER["Scale_Factor",0.999995]', 'PARAMETER["Scale_Factor",-1]'),
        ('PARAMETER["Central_Meridian",-51.0]', 'PARAMETER["Central_Meridian",200]'),
        ('PARAMETER["False_Easting",300000.0]', 'PARAMETER["False_Easting",1e999]'),
        ('PARAMETER["False_Northing",5000000.0]', 'PARAMETER["False_Northing",-]'),
        ('UNIT["Meter",1.0]]', 'UNIT["Meter",1.2.3]]'),
    ],
)
def test_prj_parameters_that_are_not_valid_numbers_raise_projection_error(old, new):
    from househunter.project import from_prj

    with pytest.raises(ProjectionError):
        from_prj(TM_POA.replace(old, new))


def test_projection_arithmetic_and_out_of_range_results_raise_projection_error():
    tm = TransverseMercator(central_meridian=-51.0)
    with pytest.raises(ProjectionError):
        tm.inverse(float("inf"), 0.0)
    with pytest.raises(ProjectionError):
        tm.inverse(1e300, 1e300)
    with pytest.raises(ProjectionError):
        TransverseMercator(central_meridian=170.0).inverse(1e9, 0.0)  # longitude above 180
    with pytest.raises(ProjectionError):
        TransverseMercator(central_meridian=-51.0, scale=0.0)
    with pytest.raises(ProjectionError):
        TransverseMercator(central_meridian=181.0)


def test_to_lat_lon_refuses_geographic_coordinates_out_of_range():
    with pytest.raises(ProjectionError):
        to_lat_lon(-51.0, 95.0, 4326)
    with pytest.raises(ProjectionError):
        to_lat_lon(float("nan"), -30.0, 4326)
