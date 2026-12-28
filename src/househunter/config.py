"""Load and validate the search configuration and its region file.

Every problem found is collected and reported at once, so a configuration can be
fixed in a single pass.
"""

from __future__ import annotations

import math
import re
import unicodedata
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
LANGUAGES = ("en", "pt-BR")
MAX_CACHE_HOURS = 24.0 * 366
REGION_ID = re.compile(r"^[a-z0-9_]+$")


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
    # Per-site values for this region, such as how the site writes the city in
    # its URLs. Site vocabulary, not search criteria.
    source_settings: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Http:
    delay_seconds: float = 5.0
    max_requests_per_site: int = 200
    contact: str = ""
    cache_hours: float = 24.0


@dataclass(frozen=True)
class Output:
    google_sheet_id: str | None = None
    credentials_env: str = "GOOGLE_APPLICATION_CREDENTIALS"
    xlsx_path: str = "data/output.xlsx"
    # Tab written in the Google Sheet and in the .xlsx file. House Hunter
    # writes only to a tab it created (it has the ID column), never to others.
    tab: str = "House Hunter"
    language: str = "en"  # column names and values: "en" or "pt-BR"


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
    data_dir: Path
    path: Path
    # Days before a listing page already read is read again (stage 3).
    read_refresh_days: float = 30.0
    # Page requests per site and run (read, removed or failed); the rest waits.
    read_max_pages_per_site: int = 100


def _read_yaml(path: Path, problems: list[str]) -> dict[str, Any] | None:
    """Return the top-level mapping, {} for an empty document, None when unreadable."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        problems.append(f"file not found: {path}")
        return None
    except UnicodeDecodeError:
        problems.append(f"{path}: not UTF-8 text")
        return None
    except OSError as exc:
        problems.append(f"cannot read {path}: {exc.strerror or exc}")
        return None
    except yaml.YAMLError as exc:
        problems.append(f"{path}: not valid YAML ({exc})")
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        problems.append(f"{path}: the top level must be a mapping")
        return None
    return data


def _mapping(value: Any, where: str, problems: list[str]) -> dict[Any, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems.append(f"'{where}' must be a mapping")
        return {}
    return value


def _section(data: dict[str, Any], key: str, problems: list[str]) -> dict[str, Any]:
    return _mapping(data.get(key), key, problems)


def _number(
    value: Any,
    where: str,
    problems: list[str],
    *,
    positive: bool = False,
    minimum: float | None = None,
    integer: bool = False,
    required: bool = False,
) -> float | None:
    """Validate a number. None means absent and is accepted unless required."""
    if value is None:
        if required:
            problems.append(f"{where} is required")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        problems.append(f"{where} must be a number, got {value!r}")
        return None
    if not math.isfinite(value):
        problems.append(f"{where} must be a finite number, got {value}")
        return None
    if integer and value != int(value):
        problems.append(f"{where} must be a whole number, got {value}")
        return None
    if positive and value <= 0:
        problems.append(f"{where} must be greater than zero, got {value}")
    if minimum is not None and value < minimum:
        problems.append(f"{where} must be at least {minimum:g}, got {value}")
    return float(value)


def _bool(value: Any, where: str, problems: list[str], default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        problems.append(f"{where} must be true or false, got {value!r}")
        return default
    return value


def _text(value: Any, where: str, problems: list[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        problems.append(f"{where} must be text, got {value!r}")
        return None
    return value.strip() or None


def _names(value: Any, where: str, problems: list[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        problems.append(f"{where} must be a list of names")
        return ()
    names = tuple(v.strip() for v in value)
    seen: set[str] = set()
    for name in names:
        if _key(name) in seen:
            problems.append(f"{where}: '{name}' is listed more than once")
        seen.add(_key(name))
    return names


def _key(name: str) -> str:
    """Comparison key for names: accents, case and spacing do not matter."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(plain.casefold().split())


def load_region(path: Path, problems: list[str]) -> Region | None:
    data = _read_yaml(path, problems)
    if data is None:
        return None
    where = path.name
    if not data:
        problems.append(f"{where}: the region file is empty")
        return None
    layers: dict[str, FloodLayer] = {}
    for layer_id, spec in _mapping(
        data.get("flood_layers"), f"{where}: flood_layers", problems
    ).items():
        spec = _mapping(spec, f"{where}: flood_layers.{layer_id}", problems)
        dist = _number(
            spec.get("default_min_distance_m"),
            f"{where}: flood_layers.{layer_id}.default_min_distance_m",
            problems,
            minimum=0,
            required=True,
        )
        name = _text(spec.get("name"), f"{where}: flood_layers.{layer_id}.name", problems)
        layers[str(layer_id)] = FloodLayer(str(layer_id), name or str(layer_id), dist or 0.0)
    bbox = data.get("bbox")
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in bbox
        )
    ):
        problems.append(f"{where}: bbox must be [south, west, north, east]")
        bbox = [0, 0, 0, 0]
    elif not (bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        problems.append(f"{where}: bbox must be ordered as [south, west, north, east]")
    region_id = _text(data.get("id"), f"{where}: id", problems)
    name = _text(data.get("name"), f"{where}: name", problems)
    if not region_id:
        problems.append(f"{where}: 'id' is required")
    elif region_id != path.stem:
        problems.append(f"{where}: id '{region_id}' must match the file name '{path.stem}'")
    if not name:
        problems.append(f"{where}: 'name' is required")
    neighborhoods = _mapping(data.get("neighborhoods"), f"{where}: neighborhoods", problems)
    if neighborhoods:
        if neighborhoods.get("source") != "shapefile_zip":
            problems.append(f"{where}: neighborhoods.source must be 'shapefile_zip'")
        if not str(neighborhoods.get("url", "")).startswith("https://"):
            problems.append(f"{where}: neighborhoods.url must be an https URL")
        if not _text(
            neighborhoods.get("name_field"), f"{where}: neighborhoods.name_field", problems
        ):
            problems.append(f"{where}: neighborhoods.name_field is required")
    dataset = _mapping(data.get("flood_dataset"), f"{where}: flood_dataset", problems)
    if dataset:
        if not str(dataset.get("download_url", "")).startswith("https://"):
            problems.append(f"{where}: flood_dataset.download_url must be an https URL")
        file_name = _text(dataset.get("file"), f"{where}: flood_dataset.file", problems)
        if not file_name or not re.fullmatch(r"[\w.-]+\.gpkg", file_name):
            problems.append(f"{where}: flood_dataset.file must be a plain .gpkg file name")
        mapped = _mapping(dataset.get("layers"), f"{where}: flood_dataset.layers", problems)
        if set(mapped) != set(layers):
            problems.append(f"{where}: flood_dataset.layers must name a table for each flood layer")
        elif not all(isinstance(v, str) and v.strip() for v in mapped.values()):
            problems.append(f"{where}: flood_dataset.layers values must be table names")
    sources = _names(data.get("sources"), f"{where}: sources", problems)
    settings: dict[str, dict[str, str]] = {}
    for site, values in _mapping(
        data.get("source_settings"), f"{where}: source_settings", problems
    ).items():
        if site not in sources:
            problems.append(f"{where}: source_settings.{site} is not in 'sources'")
            continue
        values = _mapping(values, f"{where}: source_settings.{site}", problems)
        if not all(isinstance(v, str) and v.strip() for v in values.values()):
            problems.append(f"{where}: source_settings.{site} values must be non-empty text")
            continue
        settings[str(site)] = {str(k): v.strip() for k, v in values.items()}
    return Region(
        id=region_id or path.stem,
        name=name or "",
        country=_text(data.get("country"), f"{where}: country", problems) or "",
        bbox=tuple(float(v) for v in bbox),
        neighborhoods=neighborhoods,
        flood_layers=layers,
        flood_dataset=dataset,
        open_data=_mapping(data.get("open_data"), f"{where}: open_data", problems),
        sources=sources,
        attribution=_names(data.get("attribution"), f"{where}: attribution", problems),
        source_settings=settings,
    )


def _count(section: dict[str, Any], key: str, where: str, default: int, problems: list[str]) -> int:
    """A whole number >= 0 that takes a default only when the key is absent."""
    if key not in section:
        return default
    value = _number(section[key], where, problems, minimum=0, integer=True, required=True)
    return default if value is None else int(value)


def _filters(data: dict[str, Any], mode: str | None, problems: list[str]) -> Filters:
    f = _section(data, "filters", problems)
    num = lambda k, **kw: _number(f.get(k), f"filters.{k}", problems, **kw)  # noqa: E731
    by_bedrooms: dict[int, float] = {}
    raw = _mapping(f.get("min_area_m2_by_bedrooms"), "filters.min_area_m2_by_bedrooms", problems)
    for k, v in raw.items():
        if not isinstance(k, int) or isinstance(k, bool) or k < 0:
            problems.append(f"filters.min_area_m2_by_bedrooms: key {k!r} must be a count")
            continue
        value = _number(
            v, f"filters.min_area_m2_by_bedrooms.{k}", problems, positive=True, required=True
        )
        if value is not None:
            by_bedrooms[k] = value
    if "property_types" in f:
        types = _names(f["property_types"], "filters.property_types", problems)
        if not types and f["property_types"] is not None:
            problems.append("filters.property_types must not be empty")
    else:
        types = ("apartment",)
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
        min_bedrooms=_count(f, "min_bedrooms", "filters.min_bedrooms", 1, problems),
        min_bathrooms=_count(f, "min_bathrooms", "filters.min_bathrooms", 1, problems),
        min_area_m2=num("min_area_m2", positive=True),
        min_area_m2_by_bedrooms=by_bedrooms,
        property_types=types or ("apartment",),
        require_parking=_bool(
            f.get("require_parking"), "filters.require_parking", problems, default=False
        ),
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
        if not isinstance(p, dict):
            problems.append(f"{where} needs at least a name, lat and lon")
            continue
        name = _text(p.get("name"), f"{where}.name", problems)
        if not name:
            problems.append(f"{where} needs at least a name, lat and lon")
            continue
        if _key(name) in seen:
            problems.append(f"{where}: duplicate place name '{name}'")
        seen.add(_key(name))
        lat = _number(p.get("lat"), f"{where}.lat", problems, required=True)
        lon = _number(p.get("lon"), f"{where}.lon", problems, required=True)
        if lat is None or lon is None:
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
                required=_bool(p.get("required"), f"{where}.required", problems, default=True),
            )
        )
    return tuple(out)


def _tiers(
    data: dict[str, Any], places: tuple[Place, ...], problems: list[str]
) -> tuple[tuple[Tier, ...], tuple[str, ...]]:
    n = _section(data, "neighborhoods", problems)
    raw = n.get("tiers")
    if not isinstance(raw, list) or not raw:
        problems.append("neighborhoods.tiers must be a non-empty list")
        raw = []
    place_names = {_key(p.name): p.name for p in places}
    tiers: list[Tier] = []
    owner: dict[str, str] = {}
    for i, t in enumerate(raw):
        where = f"neighborhoods.tiers[{i}]"
        label = _text(t.get("label"), f"{where}.label", problems) if isinstance(t, dict) else None
        if not label:
            problems.append(f"{where} needs a label")
            continue
        if any(x.label == label for x in tiers):
            problems.append(f"{where}: duplicate label '{label}'")
        names = _names(t.get("neighborhoods"), f"{where}.neighborhoods", problems)
        near = _text(t.get("near_place"), f"{where}.near_place", problems)
        max_km = _number(t.get("max_km"), f"{where}.max_km", problems, positive=True)
        if names and near:
            problems.append(f"{where}: use either 'neighborhoods' or 'near_place', not both")
        if near is not None:
            if _key(near) not in place_names:
                problems.append(f"{where}: near_place '{near}' is not one of the places")
            else:
                near = place_names[_key(near)]
            if max_km is None:
                problems.append(f"{where}: near_place needs max_km")
        elif max_km is not None:
            problems.append(f"{where}: max_km only makes sense with near_place")
        for name in names:
            if _key(name) in owner and owner[_key(name)] != label:
                problems.append(
                    f"neighborhood '{name}' is in tiers '{owner[_key(name)]}' and '{label}'"
                )
            owner[_key(name)] = label
        tiers.append(Tier(label, names, near, max_km))
    excluded = _names(n.get("excluded"), "neighborhoods.excluded", problems)
    for name in excluded:
        if _key(name) in owner:
            problems.append(
                f"neighborhood '{name}' is both excluded and in tier '{owner[_key(name)]}'"
            )
    return tuple(tiers), excluded


def load_config(path: str | Path, regions_dir: str | Path | None = None) -> Config:
    """Read a search configuration and its region file; raise ConfigError on problems."""
    path = Path(path)
    problems: list[str] = []
    data = _read_yaml(path, problems)
    if data is None:
        raise ConfigError(problems)

    search = _section(data, "search", problems)
    mode = search.get("mode")
    if not isinstance(mode, str) or mode not in MODES:
        problems.append(f"search.mode must be one of {', '.join(MODES)}, got {mode!r}")
        mode = None
    search_name = _text(search.get("name"), "search.name", problems)
    if not search_name:
        problems.append("search.name is required")
    region = None
    region_id = _text(search.get("region"), "search.region", problems)
    if not region_id:
        problems.append("search.region is required (a file name in config/regions/)")
    elif not REGION_ID.match(region_id):
        problems.append(
            f"search.region must be a region file name (lowercase letters, digits, _), "
            f"got {region_id!r}"
        )
    else:
        rdir = Path(regions_dir) if regions_dir else path.parent / "regions"
        region = load_region(rdir / f"{region_id}.yaml", problems)

    filters = _filters(data, mode, problems)
    places = _places(data, region, problems)
    tiers, excluded = _tiers(data, places, problems)

    flood = _section(data, "flood", problems)
    flood_enabled = _bool(flood.get("enabled"), "flood.enabled", problems, default=True)
    overrides = _mapping(flood.get("min_distance_m"), "flood.min_distance_m", problems)
    flood_min: dict[str, float] = {}
    if region is not None:
        flood_min = {k: v.default_min_distance_m for k, v in region.flood_layers.items()}
        for k, v in overrides.items():
            if k not in region.flood_layers:
                problems.append(f"flood.min_distance_m: '{k}' is not a flood layer of {region.id}")
                continue
            value = _number(v, f"flood.min_distance_m.{k}", problems, minimum=0, required=True)
            if value is not None:
                flood_min[k] = value
        if flood_enabled and not region.flood_layers:
            problems.append(f"flood.enabled is true but region {region.id} has no flood layers")

    weights: dict[str, float] = {}
    raw_w = _mapping(
        _section(data, "scoring", problems).get("weights"), "scoring.weights", problems
    )
    allowed = SCORE_CRITERIA.get(mode, ()) if mode else ()
    for k, v in raw_w.items():
        if allowed and k not in allowed:
            problems.append(
                f"scoring.weights: '{k}' is not a {mode} criterion ({', '.join(allowed)})"
            )
            continue
        value = _number(v, f"scoring.weights.{k}", problems, minimum=0, required=True)
        if value is not None:
            weights[k] = value
    if not raw_w:
        problems.append("scoring.weights is required")
    elif weights and len(weights) == len(raw_w) and abs(sum(weights.values()) - 100) > 1e-9:
        problems.append(
            f"scoring.weights must add up to 100, they add up to {sum(weights.values()):g}"
        )

    if weights.get("access") and not any(p.max_straight_km is not None for p in places):
        problems.append("scoring.weights has access: at least one place needs max_straight_km")
    if "condo_fee" in weights and filters is not None and filters.max_condo_fee is None:
        problems.append("filters.max_condo_fee is required when scoring.weights has condo_fee")

    dedup = _section(data, "dedup", problems)
    max_per_building = _count(dedup, "max_per_building", "dedup.max_per_building", 2, problems)
    if max_per_building < 1:
        problems.append("dedup.max_per_building must be at least 1")

    sources = _names(data.get("sources"), "sources", problems)
    if not sources:
        problems.append("'sources' must list at least one site")
    if region is not None:
        for s in sources:
            if s not in region.sources:
                problems.append(f"source '{s}' is not available for region {region.id}")

    h = _section(data, "http", problems)
    delay = _number(
        h.get("delay_seconds", 5.0),
        "http.delay_seconds",
        problems,
        minimum=MIN_DELAY_SECONDS,
        required=True,
    )
    cap = _count(h, "max_requests_per_site", "http.max_requests_per_site", 200, problems)
    if cap < 1:
        problems.append("http.max_requests_per_site must be at least 1")
    contact = _text(h.get("contact"), "http.contact", problems) or ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in contact):
        problems.append("http.contact must be a single line of text")
        contact = ""
    cache_hours = (
        _number(h.get("cache_hours", 24.0), "http.cache_hours", problems, minimum=0, required=True)
        or 0.0
    )
    if cache_hours > MAX_CACHE_HOURS:
        problems.append(f"http.cache_hours must be at most {MAX_CACHE_HOURS:g} (one year)")
        cache_hours = MAX_CACHE_HOURS
    http = Http(
        delay_seconds=delay or MIN_DELAY_SECONDS,
        max_requests_per_site=max(cap, 1),
        contact=contact,
        cache_hours=cache_hours,
    )
    data_dir = Path(_text(data.get("data_dir"), "data_dir", problems) or "data")
    rd = _section(data, "read", problems)
    refresh = _number(
        rd.get("refresh_days", 30.0), "read.refresh_days", problems, minimum=0, required=True
    )
    if refresh is not None and refresh > 3650:
        problems.append("read.refresh_days must be at most 3650")
        refresh = 3650.0
    max_pages = _count(rd, "max_pages_per_site", "read.max_pages_per_site", 100, problems)
    if max_pages < 1:
        problems.append("read.max_pages_per_site must be at least 1")
    o = _section(data, "output", problems)
    output = Output(
        google_sheet_id=_text(o.get("google_sheet_id"), "output.google_sheet_id", problems),
        credentials_env=_text(o.get("credentials_env"), "output.credentials_env", problems)
        or "GOOGLE_APPLICATION_CREDENTIALS",
        xlsx_path=_text(o.get("xlsx_path"), "output.xlsx_path", problems) or "data/output.xlsx",
        tab=_text(o.get("tab"), "output.tab", problems) or "House Hunter",
        language=_text(o.get("language"), "output.language", problems) or "en",
    )
    if output.language not in LANGUAGES:
        problems.append(f"output.language must be one of {', '.join(LANGUAGES)}")
    if len(output.tab) > 31 or re.search(r"[\[\]:*?/\\]", output.tab):
        problems.append("output.tab must have at most 31 characters and none of [ ] : * ? / \\")

    if problems:
        raise ConfigError(problems)
    return Config(
        name=search_name,
        mode=mode,
        region=region,
        filters=filters,
        places=places,
        tiers=tiers,
        excluded_neighborhoods=excluded,
        flood_enabled=flood_enabled,
        flood_min_distance_m=flood_min,
        weights=weights,
        max_per_building=max_per_building,
        sources=sources,
        http=http,
        output=output,
        data_dir=data_dir,
        read_refresh_days=refresh if refresh is not None else 30.0,
        read_max_pages_per_site=max(max_pages, 1),
        path=path,
    )
