"""Coordinate systems used by public layers: geographic (lat/lon) and UTM.

Transverse Mercator by the Krüger series to the third order (Karney 2011),
accurate to well under a millimeter inside a UTM zone. SIRGAS 2000 and WGS 84
share the GRS 80 / WGS 84 ellipsoid to within a few centimeters, which is far
below the accuracy of any listing's coordinates.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_A = 6378137.0
_F = 1 / 298.257222101  # GRS 80
_K0 = 0.9996
_E0 = 500000.0
_N0_SOUTH = 10000000.0

_n = _F / (2 - _F)
_RECT = _A / (1 + _n) * (1 + _n**2 / 4 + _n**4 / 64)
_ALPHA = (
    _n / 2 - 2 / 3 * _n**2 + 5 / 16 * _n**3,
    13 / 48 * _n**2 - 3 / 5 * _n**3,
    61 / 240 * _n**3,
)
_BETA = (
    _n / 2 - 2 / 3 * _n**2 + 37 / 96 * _n**3,
    1 / 48 * _n**2 + 1 / 15 * _n**3,
    17 / 480 * _n**3,
)
_DELTA = (
    2 * _n - 2 / 3 * _n**2 - 2 * _n**3,
    7 / 3 * _n**2 - 8 / 5 * _n**3,
    56 / 15 * _n**3,
)
_E2N = 2 * math.sqrt(_n) / (1 + _n)


class ProjectionError(ValueError):
    """A coordinate system that is not supported, or coordinates it cannot convert."""


def check_lat_lon(lat: float, lon: float) -> tuple[float, float]:
    """(lat, lon) unchanged when both are finite and inside the WGS 84 ranges.

    Raises ProjectionError otherwise.
    """
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ProjectionError(f"the converted coordinates are not finite ({lat}, {lon})")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ProjectionError(f"the converted coordinates are outside WGS 84 ({lat}, {lon})")
    return lat, lon


def utm_zone_of(srs_id: int) -> tuple[int, bool] | None:
    """(zone, south) for a UTM EPSG code, None for a geographic one.

    Supported: 4326 (WGS 84) and 4674 (SIRGAS 2000) geographic; 31978-31985
    (SIRGAS 2000 / UTM 18S-25S); 32601-32660 and 32701-32760 (WGS 84 / UTM)."""
    if srs_id in (4326, 4674):
        return None
    if 31978 <= srs_id <= 31985:
        return srs_id - 31978 + 18, True
    if 32601 <= srs_id <= 32660:
        return srs_id - 32600, False
    if 32701 <= srs_id <= 32760:
        return srs_id - 32700, True
    raise ProjectionError(f"coordinate system EPSG:{srs_id} is not supported")


def _central_meridian(zone: int) -> float:
    return math.radians(-183 + 6 * zone)


@dataclass(frozen=True)
class TransverseMercator:
    """A Transverse Mercator projection on the GRS 80 ellipsoid."""

    central_meridian: float  # degrees
    scale: float = _K0
    false_easting: float = _E0
    false_northing: float = 0.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.central_meridian) or not -180.0 <= self.central_meridian <= 180.0:
            raise ProjectionError("the central meridian must be a number within [-180, 180]")
        if not math.isfinite(self.scale) or self.scale <= 0.0:
            raise ProjectionError("the scale factor must be a finite number above 0")
        if not (math.isfinite(self.false_easting) and math.isfinite(self.false_northing)):
            raise ProjectionError("the false easting and false northing must be finite")

    def forward(self, lat: float, lon: float) -> tuple[float, float]:
        return _tm_forward(lat, lon, self)

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        """(lat, lon) in degrees.

        Raises ProjectionError if the arithmetic fails or the result is out of range.
        """
        try:
            lat, lon = _tm_inverse(x, y, self)
        except (ArithmeticError, ValueError) as exc:
            raise ProjectionError(f"cannot convert ({x}, {y}): {exc}") from None
        return check_lat_lon(lat, lon)


def utm(zone: int, south: bool) -> TransverseMercator:
    return TransverseMercator(
        math.degrees(_central_meridian(zone)), _K0, _E0, _N0_SOUTH if south else 0.0
    )


def to_utm(lat: float, lon: float, zone: int, south: bool) -> tuple[float, float]:
    """(easting, northing) in meters."""
    return utm(zone, south).forward(lat, lon)


def from_utm(x: float, y: float, zone: int, south: bool) -> tuple[float, float]:
    """(lat, lon) in degrees."""
    return utm(zone, south).inverse(x, y)


def _tm_forward(lat: float, lon: float, tm: TransverseMercator) -> tuple[float, float]:
    phi = math.radians(lat)
    lam = math.radians(lon - tm.central_meridian)
    t = math.sinh(math.atanh(math.sin(phi)) - _E2N * math.atanh(_E2N * math.sin(phi)))
    xi = math.atan2(t, math.cos(lam))
    eta = math.atanh(math.sin(lam) / math.sqrt(1 + t * t))
    easting = eta + sum(
        a * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, a in enumerate(_ALPHA, 1)
    )
    northing = xi + sum(
        a * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, a in enumerate(_ALPHA, 1)
    )
    x = tm.false_easting + tm.scale * _RECT * easting
    y = tm.scale * _RECT * northing + tm.false_northing
    return x, y


def _tm_inverse(x: float, y: float, tm: TransverseMercator) -> tuple[float, float]:
    xi = (y - tm.false_northing) / (tm.scale * _RECT)
    eta = (x - tm.false_easting) / (tm.scale * _RECT)
    xi1 = xi - sum(
        b * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, b in enumerate(_BETA, 1)
    )
    eta1 = eta - sum(
        b * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, b in enumerate(_BETA, 1)
    )
    chi = math.asin(math.sin(xi1) / math.cosh(eta1))
    phi = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(_DELTA, 1))
    lam = math.atan2(math.sinh(eta1), math.cos(xi1))
    return math.degrees(phi), tm.central_meridian + math.degrees(lam)


_WKT_PARAM = re.compile(r'PARAMETER\["([^"]+)"\s*,\s*(-?[\d.eE+-]+)\]')


def from_prj(wkt: str) -> TransverseMercator | None:
    """The projection of a shapefile's .prj (ESRI WKT 1). None for geographic
    coordinates (GEOGCS only); a Transverse Mercator projection on a GRS 80 /
    WGS 84 / SIRGAS 2000 datum otherwise. Anything else raises ProjectionError."""
    text = wkt.strip()

    def number(value: str, what: str) -> float:
        try:
            return float(value)
        except ValueError:
            raise ProjectionError(f"the .prj {what} is not a number: {value!r}") from None

    if text.upper().startswith("GEOGCS"):
        return None
    if not text.upper().startswith("PROJCS"):
        raise ProjectionError("the .prj is not a WKT coordinate system")
    if "TRANSVERSE_MERCATOR" not in text.upper().replace(" ", "_"):
        raise ProjectionError("only Transverse Mercator projections are supported")
    datum = re.search(r'DATUM\["([^"]*)"\s*,\s*SPHEROID\["([^"]*)"', text, re.I)
    if not datum or not re.search(
        r"GRS[ _]?1980|GRS[ _]?80|WGS[ _]?84|WGS[ _]?1984|SIRGAS",
        datum.group(1) + " " + datum.group(2),
        re.I,
    ):
        raise ProjectionError("only GRS 80 / WGS 84 / SIRGAS 2000 datums are supported")
    # The projected unit is the last UNIT of the PROJCS (the GEOGCS has degrees).
    units = re.findall(r'UNIT\["([^"]*)"\s*,\s*([\d.eE+-]+)\]', text, re.I)
    if (
        not units
        or units[-1][0].lower() not in ("meter", "metre", "m")
        or number(units[-1][1], "unit") != 1.0
    ):
        raise ProjectionError("only projections in meters are supported")
    params = {name.lower(): number(value, name) for name, value in _WKT_PARAM.findall(text)}
    if params.get("latitude_of_origin", 0.0) != 0.0:
        raise ProjectionError("a latitude of origin other than 0 is not supported")
    try:
        return TransverseMercator(
            central_meridian=params["central_meridian"],
            scale=params.get("scale_factor", 1.0),
            false_easting=params.get("false_easting", 0.0),
            false_northing=params.get("false_northing", 0.0),
        )
    except KeyError:
        raise ProjectionError("the .prj has no central meridian") from None


def to_lat_lon(x: float, y: float, srs_id: int) -> tuple[float, float]:
    """A layer's (x, y) as (lat, lon). Geographic layers store (lon, lat)."""
    zone = utm_zone_of(srs_id)
    if zone is None:
        return check_lat_lon(y, x)
    return from_utm(x, y, *zone)
