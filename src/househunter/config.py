"""Load and validate the search configuration and its region file.

Every problem found is collected and reported at once, so a configuration can be
fixed in a single pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

MODES = ("rent", "buy")
PROPERTY_TYPES = ("apartment", "house", "studio", "penthouse", "other")
SCORE_CRITERIA = {
    "rent": (
        "budget",
        "neighborhood",
        "access",
        "price_per_m2",
        "parking",
        "extra_bathroom",
        "elevator_or_low_floor",
    ),
    "buy": (
        "discount",
        "neighborhood",
        "condo_fee",
        "parking",
        "condition",
        "elevator_or_low_floor",
        "access",
    ),
}
MIN_DELAY_SECONDS = 2.0


class ConfigError(ValueError):
    """Raised with every problem found in a configuration."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Invalid configuration:\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class Filters:
    max_monthly_total: float | None = None
    max_price: float | None = None
    max_price_with_parking: float | None = None
    max_condo_fee: float | None = None
    min_bedrooms: int = 1
    min_bathrooms: int = 1
    min_area_m2: float | None = None
    min_area_m2_by_bedrooms: dict[int, float] = field(default_factory=dict)
    property_types: tuple[str, ...] = ("apartment",)
    require_parking: bool = False


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float
    max_straight_km: float | None = None
    max_walk_to_stop_m: float | None = None
    required: bool = True


@dataclass(frozen=True)
class Tier:
    label: str
    neighborhoods: tuple[str, ...] = ()
    near_place: str | None = None
    max_km: float | None = None


@dataclass(frozen=True)
class FloodLayer:
    id: str
    name: str
    default_min_distance_m: float


@dataclass(frozen=True)
class Region:
    id: str
    name: str
    country: str
    bbox: tuple[float, float, float, float]
    neighborhoods: dict[str, Any]
    flood_layers: dict[str, FloodLayer]
    flood_dataset: dict[str, Any]
    open_data: dict[str, Any]
    sources: tuple[str, ...]
    attribution: tuple[str, ...]


@dataclass(frozen=True)
class Http:
    delay_seconds: float = 5.0
    max_requests_per_site: int = 200
    contact: str = ""


@dataclass(frozen=True)
class Output:
    google_sheet_id: str | None = None
    credentials_env: str = "GOOGLE_APPLICATION_CREDENTIALS"
    xlsx_path: str = "data/output.xlsx"


@dataclass(frozen=True)
class Config:
    name: str
    mode: str
    region: Region
    filters: Filters
    places: tuple[Place, ...]
    tiers: tuple[Tier, ...]
    excluded_neighborhoods: tuple[str, ...]
    flood_enabled: bool
    flood_min_distance_m: dict[str, float]
    weights: dict[str, float]
    max_per_building: int
    sources: tuple[str, ...]
    http: Http
    output: Output
    path: Path


def _read_yaml(path: Path, problems: list[str]) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        problems.append(f"file not found: {path}")
        return {}
    except yaml.YAMLError as exc:
        problems.append(f"{path}: not valid YAML ({exc})")
        return {}
    if data is None:
        return {}
    if not isinstance(data, dict):
        problems.append(f"{path}: the top level must be a mapping")
        return {}
    return data


def _section(data: dict[str, Any], key: str, problems: list[str]) -> dict[str, Any]:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        problems.append(f"'{key}' must be a mapping")
        return {}
    return value


def _number(
    value: Any,
    where: str,
    problems: list[str],
    *,
    positive: bool = False,
    minimum: float | None = None,
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        problems.append(f"{where} must be a number, got {value!r}")
        return None
    if positive and value <= 0:
        problems.append(f"{where} must be greater than zero, got {value}")
    if minimum is not None and value < minimum:
        problems.append(f"{where} must be at least {minimum}, got {value}")
    return float(value)


def _names(value: Any, where: str, problems: list[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        problems.append(f"{where} must be a list of names")
        return ()
    return tuple(v.strip() for v in value)


def load_region(path: Path, problems: list[str]) -> Region | None:
    data = _read_yaml(path, problems)
    if not data:
        return None
    where = path.name
    layers: dict[str, FloodLayer] = {}
    for layer_id, spec in (data.get("flood_layers") or {}).items():
        spec = spec or {}
        dist = _number(
            spec.get("default_min_distance_m", 0),
            f"{where}: flood_layers.{layer_id}.default_min_distance_m",
            problems,
            minimum=0,
        )
        layers[layer_id] = FloodLayer(layer_id, str(spec.get("name") or layer_id), dist or 0.0)
    bbox = data.get("bbox")
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or not all(isinstance(v, (int, float)) for v in bbox)
    ):
        problems.append(f"{where}: bbox must be [south, west, north, east]")
        bbox = [0, 0, 0, 0]
    elif not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        problems.append(f"{where}: bbox must be ordered as [south, west, north, east]")
    for key in ("id", "name"):
        if not data.get(key):
            problems.append(f"{where}: '{key}' is required")
    if data.get("id") and data["id"] != path.stem:
        problems.append(f"{where}: id '{data['id']}' must match the file name '{path.stem}'")
    return Region(
        id=str(data.get("id", path.stem)),
        name=str(data.get("name", "")),
        country=str(data.get("country", "")),
        bbox=tuple(float(v) for v in bbox),
        neighborhoods=dict(data.get("neighborhoods") or {}),
        flood_layers=layers,
        flood_dataset=dict(data.get("flood_dataset") or {}),
        open_data=dict(data.get("open_data") or {}),
        sources=_names(data.get("sources"), f"{where}: sources", problems),
        attribution=_names(data.get("attribution"), f"{where}: attribution", problems),
    )


def _filters(data: dict[str, Any], mode: str, problems: list[str]) -> Filters:
    f = _section(data, "filters", problems)
    num = lambda k, **kw: _number(f.get(k), f"filters.{k}", problems, **kw)  # noqa: E731
    by_bedrooms: dict[int, float] = {}
    raw = f.get("min_area_m2_by_bedrooms") or {}
    if not isinstance(raw, dict):
        problems.append("filters.min_area_m2_by_bedrooms must be a mapping like {1: 35}")
    else:
        for k, v in raw.items():
            if not isinstance(k, int) or isinstance(k, bool) or k < 0:
                problems.append(f"filters.min_area_m2_by_bedrooms: key {k!r} must be a count")
                continue
            value = _number(v, f"filters.min_area_m2_by_bedrooms.{k}", problems, positive=True)
            if value is not None:
                by_bedrooms[k] = value
    types = _names(f.get("property_types", ["apartment"]), "filters.property_types", problems)
    for t in types:
        if t not in PROPERTY_TYPES:
            problems.append(
                f"filters.property_types: unknown type '{t}' ({', '.join(PROPERTY_TYPES)})"
            )
    filters = Filters(
        max_monthly_total=num("max_monthly_total", positive=True),
        max_price=num("max_price", positive=True),
        max_price_with_parking=num("max_price_with_parking", positive=True),
        max_condo_fee=num("max_condo_fee", minimum=0),
        min_bedrooms=int(num("min_bedrooms", minimum=0) or 0) if "min_bedrooms" in f else 1,
        min_bathrooms=int(num("min_bathrooms", minimum=0) or 0) if "min_bathrooms" in f else 1,
        min_area_m2=num("min_area_m2", positive=True),
        min_area_m2_by_bedrooms=by_bedrooms,
        property_types=types or ("apartment",),
        require_parking=bool(f.get("require_parking", False)),
    )
    if mode == "rent" and filters.max_monthly_total is None:
        problems.append("filters.max_monthly_total is required when search.mode is 'rent'")
    if mode == "buy" and filters.max_price is None:
        problems.append("filters.max_price is required when search.mode is 'buy'")
    if (
        filters.max_price is not None
        and filters.max_price_with_parking is not None
        and filters.max_price_with_parking < filters.max_price
    ):
        problems.append("filters.max_price_with_parking must not be lower than filters.max_price")
    return filters


def _places(data: dict[str, Any], region: Region | None, problems: list[str]) -> tuple[Place, ...]:
    raw = data.get("places") or []
    if not isinstance(raw, list):
        problems.append("'places' must be a list")
        return ()
    out: list[Place] = []
    seen: set[str] = set()
    for i, p in enumerate(raw):
        where = f"places[{i}]"
        if not isinstance(p, dict) or not p.get("name"):
            problems.append(f"{where} needs at least a name, lat and lon")
            continue
        name = str(p["name"]).strip()
        if name in seen:
            problems.append(f"{where}: duplicate place name '{name}'")
        seen.add(name)
        lat = _number(p.get("lat"), f"{where}.lat", problems)
        lon = _number(p.get("lon"), f"{where}.lon", problems)
        if lat is None or lon is None:
            problems.append(f"{where}: lat and lon are required")
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            problems.append(f"{where}: lat/lon out of range")
        elif region is not None:
            s, w, n, e = region.bbox
            if not (s <= lat <= n and w <= lon <= e):
                problems.append(f"{where}: '{name}' is outside the region bounding box")
        out.append(
            Place(
                name=name,
                lat=lat,
                lon=lon,
                max_straight_km=_number(
                    p.get("max_straight_km"), f"{where}.max_straight_km", problems, positive=True
                ),
                max_walk_to_stop_m=_number(
                    p.get("max_walk_to_stop_m"),
                    f"{where}.max_walk_to_stop_m",
                    problems,
                    positive=True,
                ),
                required=bool(p.get("required", True)),
            )
        )
    return tuple(out)


def _tiers(
    data: dict[str, Any], places: tuple[Place, ...], problems: list[str]
) -> tuple[tuple[Tier, ...], tuple[str, ...]]:
    n = _section(data, "neighborhoods", problems)
    raw = n.get("tiers") or []
    if not isinstance(raw, list) or not raw:
        problems.append("neighborhoods.tiers must be a non-empty list")
        raw = []
    place_names = {p.name for p in places}
    tiers: list[Tier] = []
    owner: dict[str, str] = {}
    for i, t in enumerate(raw):
        where = f"neighborhoods.tiers[{i}]"
        if not isinstance(t, dict) or not t.get("label"):
            problems.append(f"{where} needs a label")
            continue
        label = str(t["label"])
        if any(x.label == label for x in tiers):
            problems.append(f"{where}: duplicate label '{label}'")
        names = _names(t.get("neighborhoods"), f"{where}.neighborhoods", problems)
        near = t.get("near_place")
        max_km = _number(t.get("max_km"), f"{where}.max_km", problems, positive=True)
        if names and near:
            problems.append(f"{where}: use either 'neighborhoods' or 'near_place', not both")
        if near is not None:
            if near not in place_names:
                problems.append(f"{where}: near_place '{near}' is not one of the places")
            if max_km is None:
                problems.append(f"{where}: near_place needs max_km")
        elif max_km is not None:
            problems.append(f"{where}: max_km only makes sense with near_place")
        for name in names:
            if name in owner:
                problems.append(f"neighborhood '{name}' is in tiers '{owner[name]}' and '{label}'")
            owner[name] = label
        tiers.append(Tier(label, names, near, max_km))
    excluded = _names(n.get("excluded"), "neighborhoods.excluded", problems)
    for name in excluded:
        if name in owner:
            problems.append(f"neighborhood '{name}' is both excluded and in tier '{owner[name]}'")
    return tuple(tiers), excluded


def load_config(path: str | Path, regions_dir: str | Path | None = None) -> Config:
    """Read a search configuration and its region file; raise ConfigError on problems."""
    path = Path(path)
    problems: list[str] = []
    data = _read_yaml(path, problems)
    if problems:
        raise ConfigError(problems)

    search = _section(data, "search", problems)
    mode = search.get("mode")
    if mode not in MODES:
        problems.append(f"search.mode must be one of {', '.join(MODES)}, got {mode!r}")
    region = None
    region_id = search.get("region")
    if not region_id:
        problems.append("search.region is required (a file name in config/regions/)")
    else:
        rdir = Path(regions_dir) if regions_dir else path.parent / "regions"
        region = load_region(rdir / f"{region_id}.yaml", problems)

    filters = _filters(data, mode, problems)
    places = _places(data, region, problems)
    tiers, excluded = _tiers(data, places, problems)

    flood = _section(data, "flood", problems)
    flood_enabled = bool(flood.get("enabled", True))
    flood_min: dict[str, float] = {}
    if region is not None:
        flood_min = {k: v.default_min_distance_m for k, v in region.flood_layers.items()}
        for k, v in (flood.get("min_distance_m") or {}).items():
            if k not in region.flood_layers:
                problems.append(f"flood.min_distance_m: '{k}' is not a flood layer of {region.id}")
                continue
            value = _number(v, f"flood.min_distance_m.{k}", problems, minimum=0)
            if value is not None:
                flood_min[k] = value
        if flood_enabled and not region.flood_layers:
            problems.append(f"flood.enabled is true but region {region.id} has no flood layers")

    weights: dict[str, float] = {}
    raw_w = _section(_section(data, "scoring", problems), "weights", problems)
    allowed = SCORE_CRITERIA.get(mode, ())
    for k, v in raw_w.items():
        if allowed and k not in allowed:
            problems.append(
                f"scoring.weights: '{k}' is not a {mode} criterion ({', '.join(allowed)})"
            )
            continue
        value = _number(v, f"scoring.weights.{k}", problems, minimum=0)
        if value is not None:
            weights[k] = value
    if not weights:
        problems.append("scoring.weights is required")
    elif abs(sum(weights.values()) - 100) > 1e-9:
        problems.append(
            f"scoring.weights must add up to 100, they add up to {sum(weights.values()):g}"
        )

    dedup = _section(data, "dedup", problems)
    max_per_building = _number(
        dedup.get("max_per_building", 2), "dedup.max_per_building", problems, minimum=1
    )

    sources = _names(data.get("sources"), "sources", problems)
    if not sources:
        problems.append("'sources' must list at least one site")
    if region is not None:
        for s in sources:
            if s not in region.sources:
                problems.append(f"source '{s}' has no collector for region {region.id}")

    h = _section(data, "http", problems)
    http = Http(
        delay_seconds=_number(
            h.get("delay_seconds", 5), "http.delay_seconds", problems, minimum=MIN_DELAY_SECONDS
        )
        or MIN_DELAY_SECONDS,
        max_requests_per_site=int(
            _number(
                h.get("max_requests_per_site", 200),
                "http.max_requests_per_site",
                problems,
                minimum=1,
            )
            or 1
        ),
        contact=str(h.get("contact") or ""),
    )
    o = _section(data, "output", problems)
    output = Output(
        google_sheet_id=(str(o["google_sheet_id"]) if o.get("google_sheet_id") else None),
        credentials_env=str(o.get("credentials_env") or "GOOGLE_APPLICATION_CREDENTIALS"),
        xlsx_path=str(o.get("xlsx_path") or "data/output.xlsx"),
    )
    if not search.get("name"):
        problems.append("search.name is required")

    if problems:
        raise ConfigError(problems)
    return Config(
        name=str(search["name"]),
        mode=mode,
        region=region,
        filters=filters,
        places=places,
        tiers=tiers,
        excluded_neighborhoods=excluded,
        flood_enabled=flood_enabled,
        flood_min_distance_m=flood_min,
        weights=weights,
        max_per_building=int(max_per_building or 2),
        sources=sources,
        http=http,
        output=output,
        path=path,
    )
