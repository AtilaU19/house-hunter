"""Load and validate the search configuration and its region file.

Every problem found is collected and reported at once, so a configuration can be
fixed in a single pass.
"""

from __future__ import annotations

import difflib
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:  # the sales module imports places, which imports this module
    from househunter.sales import SalesFormat

MODES = ("rent", "buy")
PROPERTY_TYPES = ("apartment", "house", "studio", "penthouse", "other")
# What each type of search usually weighs. Every criterion works in both: these
# only decide what the wizard asks first.
USUAL_CRITERIA = {
    "rent": (
        "budget",
        "neighborhood",
        "access",
        "flood",
        "price_per_m2",
        "parking",
        "extra_bathroom",
        "elevator_or_low_floor",
    ),
    "buy": (
        "discount",
        "neighborhood",
        "access",
        "flood",
        "condo_fee",
        "parking",
        "condition",
        "elevator_or_low_floor",
    ),
}
SCORE_CRITERIA = tuple(dict.fromkeys(c for usual in USUAL_CRITERIA.values() for c in usual))
PRICE_SOURCES = ("listings", "sales")
# Every key a search file may hold, per section.
KEYS: dict[str, tuple[str, ...]] = {
    "search": ("name", "mode", "region"),
    "filters": (
        "max_monthly_total",
        "max_price",
        "max_price_with_parking",
        "max_condo_fee",
        "max_condo_fee_exception",
        "condo_fee_exception_discount_pct",
        "min_discount_pct",
        "min_discount_pct_with_parking",
        "min_bedrooms",
        "min_bathrooms",
        "min_area_m2",
        "min_area_m2_by_bedrooms",
        "property_types",
        "require_parking",
    ),
    "neighborhoods": ("only_listed", "tiers", "excluded"),
    "price_reference": (
        "source",
        "months",
        "min_area_m2",
        "max_area_m2",
        "max_year_built",
        "min_samples",
    ),
    "flood": ("enabled", "maps", "min_distance_m"),
    "scoring": ("weights",),
    "dedup": ("max_per_building",),
    "http": ("delay_seconds", "max_requests_per_site", "contact", "cache_hours"),
    "read": ("refresh_days", "max_pages_per_site"),
    "output": ("google_sheet_id", "credentials_env", "xlsx_path", "tab", "language"),
}
FLOOD_MAP_KEYS = ("min_distance_m", "required")
TOP_KEYS = (*KEYS, "places", "sources", "data_dir", "layers_dir")
PLACE_KEYS = (
    "name",
    "lat",
    "lon",
    "max_straight_km",
    "max_walk_to_stop_m",
    "max_transit_minutes",
    "required",
)
TIER_KEYS = ("label", "neighborhoods", "near_place", "max_km")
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
    # Discount = 1 - (price per m2 / reference per m2), in percent.
    min_discount_pct: float | None = None
    min_discount_pct_with_parking: float | None = None  # lower than min_discount_pct
    max_condo_fee_exception: float | None = None  # above max_condo_fee, up to here
    condo_fee_exception_discount_pct: float | None = None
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
    max_straight_km: float | None = None  # close enough without transit
    # Or a direct line whose walk at each end is at most this (estimated walk).
    max_walk_to_stop_m: float | None = None
    max_transit_minutes: float | None = None  # door to door; None: no limit
    required: bool = True

    @property
    def has_limit(self) -> bool:
        return self.max_straight_km is not None or self.max_walk_to_stop_m is not None


@dataclass(frozen=True)
class Tier:
    label: str
    neighborhoods: tuple[str, ...] = ()
    near_place: str | None = None
    max_km: float | None = None


@dataclass(frozen=True)
class PriceReference:
    """Where the R$/m² reference of each neighborhood comes from."""

    source: str = "listings"  # "listings" (asking prices) or "sales" (real sales, buy only)
    months: int = 18  # sales: how far back the sales count
    min_area_m2: float | None = None  # sales: area range of comparable sales
    max_area_m2: float | None = None
    max_year_built: int | None = None
    min_samples: int = 5  # sales: fewer sales in a neighborhood give no reference


@dataclass(frozen=True)
class SalesSource:
    """The region's file of real sales (for example a city's transfer tax records)."""

    license: str
    files: tuple[str, ...]  # https URLs of .zip or .csv files
    format: SalesFormat


@dataclass(frozen=True)
class TransitSource:
    """The region's public transport schedule: a GTFS zip."""

    license: str
    url: str


@dataclass(frozen=True)
class FloodLayer:
    """One map of a hazard the region offers: a flood that happened or a scenario."""

    id: str
    name: str
    default_min_distance_m: float
    name_pt: str | None = None
    default: bool = True  # used when the search does not choose its maps

    def shown(self, language: str) -> str:
        return self.name_pt if language == "pt-BR" and self.name_pt else self.name


@dataclass(frozen=True)
class FloodMap:
    """A map the search chose and what it asks of a property."""

    min_distance_m: float  # 0: outside the area is enough
    required: bool = True  # False: closer than that costs points and fails nothing


@dataclass(frozen=True)
class Region:
    id: str
    name: str
    country: str
    bbox: tuple[float, float, float, float]
    neighborhoods: dict[str, Any]
    flood_layers: dict[str, FloodLayer]
    flood_dataset: dict[str, Any]
    sources: tuple[str, ...]
    attribution: tuple[str, ...]
    # Per-site values for this region, such as how the site writes the city in
    # its URLs. Site vocabulary, not search criteria.
    source_settings: dict[str, dict[str, str]] = field(default_factory=dict)
    sales: SalesSource | None = None
    transit: TransitSource | None = None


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
    flood_maps: dict[str, FloodMap]  # the maps the search chose, by layer id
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
    # Every tier must name neighborhoods or a near place; a listing outside them fails.
    only_listed_neighborhoods: bool = False
    price_reference: PriceReference = field(default_factory=PriceReference)
    # Downloaded layers and sales files; None means data_dir/layers.
    layers_dir: Path | None = None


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
    section = _mapping(data.get(key), key, problems)
    _known_keys(section, KEYS[key], f"{key}.", problems)
    return section


def _known_keys(
    section: dict[Any, Any], known: tuple[str, ...], where: str, problems: list[str]
) -> None:
    """A key nobody reads is an error, not silence: a misspelled filter would do nothing."""
    for key in section:
        if key in known:
            continue
        close = difflib.get_close_matches(str(key), known, n=1)
        hint = f" (did you mean {close[0]}?)" if close else f" (keys: {', '.join(known)})"
        problems.append(f"{where}{key} is not a key{hint}")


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
    """Comparison key for names, the same rule as places.name_key: accents, case,
    spaces and punctuation do not matter ("Mont'Serrat" is "Mont Serrat")."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return "".join(re.findall(r"[a-z0-9]+", plain.casefold()))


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
        layers[str(layer_id)] = FloodLayer(
            str(layer_id),
            name or str(layer_id),
            dist or 0.0,
            _text(spec.get("name_pt"), f"{where}: flood_layers.{layer_id}.name_pt", problems),
            _bool(
                spec.get("default"),
                f"{where}: flood_layers.{layer_id}.default",
                problems,
                default=True,
            ),
        )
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
        # A file that covers more than the city: only the rows with these values.
        only = _mapping(neighborhoods.get("where"), f"{where}: neighborhoods.where", problems)
        if not all(isinstance(v, str) and v.strip() for v in only.values()):
            problems.append(f"{where}: neighborhoods.where values must be non-empty text (quoted)")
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
    sales = _sales_source(data, where, problems)
    return Region(
        id=region_id or path.stem,
        name=name or "",
        country=_text(data.get("country"), f"{where}: country", problems) or "",
        bbox=tuple(float(v) for v in bbox),
        neighborhoods=neighborhoods,
        flood_layers=layers,
        flood_dataset=dataset,
        sources=sources,
        attribution=_names(data.get("attribution"), f"{where}: attribution", problems),
        source_settings=settings,
        sales=sales,
        transit=_transit_source(data, where, problems),
    )


def _transit_source(data: dict[str, Any], where: str, problems: list[str]) -> TransitSource | None:
    raw = data.get("transit")
    if raw is None:
        return None
    raw = _mapping(raw, f"{where}: transit", problems)
    _known_keys(raw, ("license", "url"), f"{where}: transit.", problems)
    license_ = _text(raw.get("license"), f"{where}: transit.license", problems)
    if not license_:
        problems.append(f"{where}: transit.license is required")
    url = _text(raw.get("url"), f"{where}: transit.url", problems)
    if not url or not url.startswith("https://") or not url.split("?")[0].endswith(".zip"):
        problems.append(f"{where}: transit.url must be the https address of a GTFS .zip")
        return None
    return TransitSource(license=license_ or "", url=url)


def _sales_source(data: dict[str, Any], where: str, problems: list[str]) -> SalesSource | None:
    raw = data.get("sales_data")
    if raw is None:
        return None
    raw = _mapping(raw, f"{where}: sales_data", problems)
    for key in raw:
        if key not in ("license", "files", "format"):
            problems.append(f"{where}: sales_data.{key} is not a key (license, files, format)")
    license_ = _text(raw.get("license"), f"{where}: sales_data.license", problems)
    if not license_:
        problems.append(f"{where}: sales_data.license is required")
    files: list[str] = []
    names: set[str] = set()
    raw_files = raw.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        problems.append(f"{where}: sales_data.files must be a non-empty list of URLs")
        raw_files = []
    for url in raw_files:
        if not isinstance(url, str) or not url.startswith("https://"):
            problems.append(f"{where}: sales_data.files must hold https URLs, got {url!r}")
            continue
        if not url.lower().split("?")[0].endswith((".zip", ".csv")):
            problems.append(f"{where}: sales_data.files must end in .zip or .csv: {url}")
            continue
        name = url.split("?")[0].rsplit("/", 1)[-1]
        if name in names:
            problems.append(f"{where}: sales_data.files has two files named {name}")
        names.add(name)
        files.append(url)
    if "format" not in raw:
        problems.append(f"{where}: sales_data.format is required")
        return None
    from househunter.sales import SalesError, format_from_mapping

    try:
        fmt = format_from_mapping(raw["format"])
    except SalesError as exc:
        problems.append(f"{where}: sales_data.format: {exc}")
        return None
    if not files or not license_:
        return None
    return SalesSource(license=license_, files=tuple(files), format=fmt)


def _count(section: dict[str, Any], key: str, where: str, default: int, problems: list[str]) -> int:
    """A whole number >= 0 that takes a default only when the key is absent."""
    if key not in section:
        return default
    value = _number(section[key], where, problems, minimum=0, integer=True, required=True)
    return default if value is None else int(value)


RENT_ONLY_FILTERS = ("max_monthly_total",)
BUY_ONLY_FILTERS = ("max_price", "max_price_with_parking")


def _filters(data: dict[str, Any], mode: str | None, problems: list[str]) -> Filters:
    f = _section(data, "filters", problems)
    num = lambda k, **kw: _number(f.get(k), f"filters.{k}", problems, **kw)  # noqa: E731

    def pct(k: str) -> float | None:
        value = num(k, minimum=0)
        if value is not None and value > 100:
            problems.append(f"filters.{k} must be at most 100, got {value:g}")
        return value

    foreign = {"rent": BUY_ONLY_FILTERS, "buy": RENT_ONLY_FILTERS}.get(mode or "", ())
    for k in foreign:
        if f.get(k) is not None:
            other = "buy" if mode == "rent" else "rent"
            problems.append(f"filters.{k} applies only to {other} searches (search.mode {other})")
    min_disc = pct("min_discount_pct")
    min_disc_parking = pct("min_discount_pct_with_parking")
    condo_exception = num("max_condo_fee_exception", minimum=0)
    exception_disc = pct("condo_fee_exception_discount_pct")
    if min_disc_parking is not None:
        if min_disc is None:
            problems.append(
                "filters.min_discount_pct_with_parking requires filters.min_discount_pct"
            )
        elif min_disc_parking > min_disc:
            problems.append(
                "filters.min_discount_pct_with_parking must not be higher than "
                "filters.min_discount_pct"
            )
    if condo_exception is not None and f.get("max_condo_fee") is None:
        problems.append("filters.max_condo_fee_exception requires filters.max_condo_fee")
    if exception_disc is not None and condo_exception is None:
        problems.append(
            "filters.condo_fee_exception_discount_pct requires filters.max_condo_fee_exception"
        )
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
        min_discount_pct=min_disc,
        min_discount_pct_with_parking=min_disc_parking,
        max_condo_fee_exception=condo_exception,
        condo_fee_exception_discount_pct=exception_disc,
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
    if (
        filters.max_condo_fee is not None
        and filters.max_condo_fee_exception is not None
        and filters.max_condo_fee_exception < filters.max_condo_fee
    ):
        problems.append(
            "filters.max_condo_fee_exception must not be lower than filters.max_condo_fee"
        )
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
        _known_keys(p, PLACE_KEYS, f"{where}.", problems)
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
        minutes = _number(
            p.get("max_transit_minutes"), f"{where}.max_transit_minutes", problems, positive=True
        )
        if minutes is not None and p.get("max_walk_to_stop_m") is None:
            problems.append(f"{where}.max_transit_minutes requires max_walk_to_stop_m")
        required = _bool(p.get("required"), f"{where}.required", problems, default=True)
        limits = (p.get("max_straight_km"), p.get("max_walk_to_stop_m"))
        if required and all(v is None for v in limits):
            problems.append(
                f"{where}: a required place needs max_straight_km or max_walk_to_stop_m "
                "(or required: false)"
            )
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
                max_transit_minutes=minutes,
                required=required,
            )
        )
    return tuple(out)


def _tiers(
    data: dict[str, Any], places: tuple[Place, ...], problems: list[str]
) -> tuple[tuple[Tier, ...], tuple[str, ...], bool]:
    n = _section(data, "neighborhoods", problems)
    only_listed = _bool(n.get("only_listed"), "neighborhoods.only_listed", problems, False)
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
        _known_keys(t, TIER_KEYS, f"{where}.", problems)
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
    if only_listed:
        for tier in tiers:
            if not tier.neighborhoods and tier.near_place is None:
                problems.append(
                    f"neighborhoods.only_listed: tier '{tier.label}' has neither neighborhoods "
                    "nor near_place (a catch-all tier contradicts only_listed)"
                )
        if not any(tier.neighborhoods for tier in tiers):
            problems.append("neighborhoods.only_listed needs at least one tier with neighborhoods")
    return tuple(tiers), excluded, only_listed


def _price_reference(
    data: dict[str, Any], mode: str | None, region: Region | None, problems: list[str]
) -> PriceReference:
    raw = _section(data, "price_reference", problems)
    source = _text(raw.get("source"), "price_reference.source", problems) or "listings"
    if source not in PRICE_SOURCES:
        problems.append(f"price_reference.source must be one of {', '.join(PRICE_SOURCES)}")
    months = _count(raw, "months", "price_reference.months", 18, problems)
    min_samples = _count(raw, "min_samples", "price_reference.min_samples", 5, problems)
    if min_samples < 1:
        problems.append("price_reference.min_samples must be at least 1")
    min_area = _number(
        raw.get("min_area_m2"), "price_reference.min_area_m2", problems, positive=True
    )
    max_area = _number(
        raw.get("max_area_m2"), "price_reference.max_area_m2", problems, positive=True
    )
    if min_area is not None and max_area is not None and min_area > max_area:
        problems.append("price_reference.min_area_m2 must not be larger than max_area_m2")
    max_year = _number(
        raw.get("max_year_built"),
        "price_reference.max_year_built",
        problems,
        positive=True,
        integer=True,
    )
    if source == "listings":
        for k in raw:
            if k in KEYS["price_reference"] and k != "source" and raw[k] is not None:
                problems.append(f"price_reference.{k} applies only to source: sales")
    if source == "sales":
        if mode is not None and mode != "buy":
            problems.append("price_reference.source 'sales' is only for buy searches")
        if region is not None and region.sales is None:
            problems.append(
                f"price_reference.source is 'sales' but region {region.id} has no sales_data"
            )
    return PriceReference(
        source=source,
        months=months,
        min_area_m2=min_area,
        max_area_m2=max_area,
        max_year_built=None if max_year is None else int(max_year),
        min_samples=max(min_samples, 1),
    )


def _flood_maps(
    flood: dict[str, Any], enabled: bool, region: Region, problems: list[str]
) -> dict[str, FloodMap]:
    """The maps the search chose. ``maps`` gives each one its distance and whether it
    is required; ``min_distance_m`` is the short form, with only the distances.
    Without either, the region's default maps."""
    if "maps" in flood and "min_distance_m" in flood:
        problems.append("flood: use either maps or min_distance_m, not both")
    key = "maps" if "maps" in flood else "min_distance_m"
    layers = region.flood_layers
    if flood.get(key) is None:
        chosen = {k: FloodMap(v.default_min_distance_m) for k, v in layers.items() if v.default}
        if enabled and layers and not chosen:
            problems.append(f"flood.maps must choose from the maps of {region.id}: {_ids(layers)}")
        return chosen
    raw = _mapping(flood[key], f"flood.{key}", problems)
    chosen = {}
    for name, value in raw.items():
        where = f"flood.{key}.{name}"
        if name not in layers:
            offered = _ids(layers) or "none"
            problems.append(f"flood.{key}: '{name}' is not a flood map of {region.id} ({offered})")
            continue
        spec = value
        if key == "min_distance_m":
            spec = {"min_distance_m": value}
        spec = _mapping(spec, where, problems)
        _known_keys(spec, FLOOD_MAP_KEYS, f"{where}.", problems)
        meters: float | None = layers[name].default_min_distance_m
        if key == "min_distance_m" or "min_distance_m" in spec:
            at = where if key == "min_distance_m" else f"{where}.min_distance_m"
            meters = _number(spec["min_distance_m"], at, problems, minimum=0, required=True)
        required = _bool(spec.get("required"), f"{where}.required", problems, default=True)
        if meters is not None:
            chosen[str(name)] = FloodMap(meters, required)
    if enabled and layers and not raw:
        problems.append(f"flood.{key} is empty: choose a map or set flood.enabled to false")
    return chosen


def _ids(layers: dict[str, FloodLayer]) -> str:
    return ", ".join(layers)


def load_config(path: str | Path, regions_dir: str | Path | None = None) -> Config:
    """Read a search configuration and its region file; raise ConfigError on problems."""
    path = Path(path)
    problems: list[str] = []
    data = _read_yaml(path, problems)
    if data is None:
        raise ConfigError(problems)
    _known_keys(data, TOP_KEYS, "", problems)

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
    tiers, excluded, only_listed = _tiers(data, places, problems)
    price_reference = _price_reference(data, mode, region, problems)

    flood = _section(data, "flood", problems)
    flood_enabled = _bool(flood.get("enabled"), "flood.enabled", problems, default=True)
    flood_maps: dict[str, FloodMap] = {}
    if region is not None:
        flood_maps = _flood_maps(flood, flood_enabled, region, problems)
        if flood_enabled and not region.flood_layers:
            problems.append(f"flood.enabled is true but region {region.id} has no flood layers")

    weights: dict[str, float] = {}
    raw_w = _mapping(
        _section(data, "scoring", problems).get("weights"), "scoring.weights", problems
    )
    for k, v in raw_w.items():
        if k not in SCORE_CRITERIA:
            problems.append(
                f"scoring.weights: '{k}' is not a criterion ({', '.join(SCORE_CRITERIA)})"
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

    if weights.get("access") and not any(p.has_limit for p in places):
        problems.append(
            "scoring.weights has access: at least one place needs max_straight_km "
            "or max_walk_to_stop_m"
        )
    if weights.get("flood") and not (flood_enabled and flood_maps):
        problems.append("scoring.weights has flood: flood.enabled must be true, with a map")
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
    layers_text = _text(data.get("layers_dir"), "layers_dir", problems)
    layers = Path(layers_text) if layers_text else None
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
        flood_maps=flood_maps,
        weights=weights,
        max_per_building=max_per_building,
        sources=sources,
        http=http,
        output=output,
        data_dir=data_dir,
        read_refresh_days=refresh if refresh is not None else 30.0,
        read_max_pages_per_site=max(max_pages, 1),
        only_listed_neighborhoods=only_listed,
        price_reference=price_reference,
        layers_dir=layers,
        path=path,
    )
