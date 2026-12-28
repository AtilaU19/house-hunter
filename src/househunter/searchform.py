"""The search file as a form, and back.

The browser page (househunter.app) edits the same YAML file the terminal wizard
writes. A form is plain JSON with one field per question. Keys of the file the form
does not have (cache, dedup, sales rules...) are kept as they are; comments are not,
so the previous version is always copied to ``backups`` first. Nothing is saved
unless the real loader accepts it.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from househunter.collectors import supports_mode
from househunter.config import (
    MODES,
    PROPERTY_TYPES,
    SCORE_CRITERIA,
    USUAL_CRITERIA,
    Config,
    ConfigError,
    Region,
    Tier,
    load_config,
)
from househunter.places import name_key
from househunter.wizard import MIN_PRICE, MIN_RENT, TEXTS, parse_sheet, tidy

BACKUPS = "backups"
# The files a person's searches live in; examples and regions are not searches.
SEARCH_FILE = re.compile(r"^local([.-][A-Za-z0-9_-]+)?\.yaml$")
CEILINGS = {"rent": "max_monthly_total", "buy": "max_price"}
# Filters that are a number or empty, with the smallest value each takes.
NUMBERS: dict[str, float] = {
    "max_monthly_total": MIN_RENT,
    "max_price": MIN_PRICE,
    "max_price_with_parking": MIN_PRICE,
    "max_condo_fee": 0,
    "max_condo_fee_exception": 0,
    "condo_fee_exception_discount_pct": 0,
    "min_discount_pct": 0,
    "min_discount_pct_with_parking": 0,
    "min_area_m2": 1,
}
PERCENTS = ("condo_fee_exception_discount_pct", "min_discount_pct", "min_discount_pct_with_parking")
COUNTS = ("min_bedrooms", "min_bathrooms")
PLACE_LIMITS = ("max_straight_km", "max_walk_to_stop_m", "max_transit_minutes")


class FormError(ValueError):
    """Answers that cannot be saved: a list of {"field", "key", ...values}. The page
    shows the text of ``key`` next to ``field``; "raw" carries its own ``text``."""

    def __init__(self, problems: list[dict[str, Any]]):
        super().__init__("; ".join(f"{p['field']}: {p['key']}" for p in problems))
        self.problems = problems


class Conflict(ValueError):
    """The file changed on disk after the form was opened."""


# --- the files ------------------------------------------------------------------------


def search_files(folder: Path) -> dict[str, Path]:
    """The person's searches: {id: file}. The id is the file name without .yaml."""
    if not folder.is_dir():
        return {}
    return {
        p.stem: p for p in sorted(folder.iterdir()) if p.is_file() and SEARCH_FILE.match(p.name)
    }


def version_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", plain))[:40].strip("-") or "search"


# --- file -> form ----------------------------------------------------------------------


def usable_sites(region: Region, mode: str) -> list[str]:
    return [
        s
        for s in region.sources
        if supports_mode(s, region.source_settings.get(s, {}), mode) is not False
    ]


def new_form(mode: str, region: Region, language: str) -> dict[str, Any]:
    """The form of a search that does not exist yet, with the wizard's defaults."""
    texts = TEXTS[language]
    form: dict[str, Any] = {
        "name": texts["name_default_" + mode].format(city=region.name.split(",")[0].strip()),
        "mode": mode,
        "region": region.id,
        **{key: None for key in NUMBERS},
        "min_bedrooms": 1,
        "min_bathrooms": 1,
        "min_area_by_bedrooms": [],
        "property_types": ["apartment"],
        "require_parking": False,
        "price_source": "sales" if mode == "buy" and region.sales is not None else "listings",
        "places": [],
        "only_listed": False,
        "tiers": [
            {"label": "P1", "neighborhoods": [], "near_place": None, "max_km": None, "rest": False}
        ],
        "excluded": [],
        "flood_enabled": bool(region.flood_layers),
        "flood_maps": {
            k: {"min_distance_m": v.default_min_distance_m, "required": True}
            for k, v in region.flood_layers.items()
            if v.default
        },
        "weights": {c: 20 if c in USUAL_CRITERIA[mode] else 0 for c in SCORE_CRITERIA},
        "sources": usable_sites(region, mode),
        "google_sheet_id": None,
        "max_requests_per_site": 200,
        "max_pages_per_site": 100,
    }
    return form


def _takes_the_rest(tier: Tier) -> bool:
    """The tier of every neighborhood no other tier names. The form shows it last, the
    only place where the others count."""
    return not tier.neighborhoods and tier.near_place is None


def form_of(cfg: Config) -> dict[str, Any]:
    """The form of an existing search, from its loaded configuration."""
    f = cfg.filters
    return {
        "name": cfg.name,
        "mode": cfg.mode,
        "region": cfg.region.id,
        **{key: getattr(f, key) for key in NUMBERS},
        "min_bedrooms": f.min_bedrooms,
        "min_bathrooms": f.min_bathrooms,
        "min_area_by_bedrooms": sorted([k, v] for k, v in f.min_area_m2_by_bedrooms.items()),
        "property_types": list(f.property_types),
        "require_parking": f.require_parking,
        "price_source": cfg.price_reference.source,
        "places": [
            {
                "name": p.name,
                "lat": p.lat,
                "lon": p.lon,
                **{k: getattr(p, k) for k in PLACE_LIMITS},
                "required": p.required,
            }
            for p in cfg.places
        ],
        "only_listed": cfg.only_listed_neighborhoods,
        "tiers": [
            {
                "label": t.label,
                "neighborhoods": list(t.neighborhoods),
                "near_place": t.near_place,
                "max_km": t.max_km,
                "rest": _takes_the_rest(t),
            }
            for t in sorted(cfg.tiers, key=_takes_the_rest)
        ],
        "excluded": list(cfg.excluded_neighborhoods),
        "flood_enabled": cfg.flood_enabled,
        "flood_maps": {
            k: {"min_distance_m": m.min_distance_m, "required": m.required}
            for k, m in cfg.flood_maps.items()
        },
        "weights": {c: cfg.weights.get(c, 0) for c in SCORE_CRITERIA},
        "sources": list(cfg.sources),
        "google_sheet_id": cfg.output.google_sheet_id,
        "max_requests_per_site": cfg.http.max_requests_per_site,
        "max_pages_per_site": cfg.read_max_pages_per_site,
    }


# --- form -> file ----------------------------------------------------------------------


class _Answers:
    """Reads the form's fields, collecting every problem."""

    def __init__(self, form: dict[str, Any]):
        self.form = form
        self.problems: list[dict[str, Any]] = []

    def fail(self, field: str, key: str, **values: Any) -> None:
        self.problems.append({"field": field, "key": key, **values})

    def number(
        self,
        value: Any,
        field: str,
        *,
        low: float = 0,
        high: float | None = None,
        required: bool = False,
        whole: bool = False,
    ) -> float | None:
        if value is None:
            if required:
                self.fail(field, "err_required")
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not abs(value) < 1e15  # nor infinite, nor "not a number"
        ):
            self.fail(field, "err_number")
            return None
        if whole and value != int(value):
            self.fail(field, "err_whole")
            return None
        if value < low:
            self.fail(field, "err_low", value=low)
            return None
        if high is not None and value > high:
            self.fail(field, "err_high", value=high)
            return None
        return int(value) if whole else float(value)

    def text(self, value: Any, field: str) -> str | None:
        if value is not None and not isinstance(value, str):
            self.fail(field, "err_text")
            return None
        text = " ".join((value or "").split())
        return text[:120] or None

    def names(self, value: Any, field: str) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            self.fail(field, "err_text")
            return []
        return list({name_key(v): v.strip() for v in reversed(value) if name_key(v)}.values())[::-1]

    def items(self, key: str) -> list[dict[str, Any]]:
        value = self.form.get(key)
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            self.fail(key, "err_text")
            return []
        return value

    def yes(self, key: str) -> bool:
        return self.form.get(key) is True


def _filters(a: _Answers, mode: str, old: dict[str, Any]) -> dict[str, Any]:
    """The filters section; the rent ceiling and the buy ceilings exclude each other."""
    form = a.form
    foreign = {"rent": ("max_price", "max_price_with_parking"), "buy": ("max_monthly_total",)}
    out = {k: v for k, v in old.items() if k not in NUMBERS}
    for key, low in NUMBERS.items():
        if key in foreign[mode]:
            continue
        value = a.number(
            form.get(key),
            key,
            low=low,
            high=100 if key in PERCENTS else None,
            required=key == CEILINGS[mode],
        )
        if value is not None:
            out[key] = value
    # A field that depends on an empty one means nothing: it is dropped, as in the wizard.
    if "max_condo_fee" not in out:
        out.pop("max_condo_fee_exception", None)
    if "max_condo_fee_exception" not in out:
        out.pop("condo_fee_exception_discount_pct", None)
    if "min_discount_pct" not in out:
        out.pop("min_discount_pct_with_parking", None)
    for high, low in (
        ("max_price_with_parking", "max_price"),
        ("max_condo_fee_exception", "max_condo_fee"),
    ):
        if out.get(high) is not None and out.get(low) is not None and out[high] < out[low]:
            a.fail(high, "err_low", value=out[low])
    less, more = out.get("min_discount_pct_with_parking"), out.get("min_discount_pct")
    if less is not None and more is not None and less > more:
        a.fail("min_discount_pct_with_parking", "err_high", value=more)
    for key in COUNTS:
        value = a.number(form.get(key), key, required=True, whole=True)
        if value is not None:
            out[key] = value
    by_bedrooms: dict[int, float] = {}
    pairs = form.get("min_area_by_bedrooms")
    for pair in pairs if isinstance(pairs, list) else []:
        if not isinstance(pair, list) or len(pair) != 2:
            a.fail("min_area_by_bedrooms", "err_number")
            continue
        rooms = a.number(pair[0], "min_area_by_bedrooms", required=True, whole=True)
        area = a.number(pair[1], "min_area_by_bedrooms", low=1, required=True)
        if rooms in by_bedrooms:
            a.fail("min_area_by_bedrooms", "err_repeated", name=str(rooms))
        elif rooms is not None and area is not None:
            by_bedrooms[int(rooms)] = area
    out["min_area_m2_by_bedrooms"] = by_bedrooms
    types = form.get("property_types")
    chosen = [t for t in PROPERTY_TYPES if isinstance(types, list) and t in types]
    if not chosen:
        a.fail("property_types", "err_choose")
    out["property_types"] = chosen
    out["require_parking"] = a.yes("require_parking")
    return out


def _places(a: _Answers, region: Region) -> list[dict[str, Any]]:
    south, west, north, east = region.bbox
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(a.items("places")):
        field = f"places.{i}"
        name = a.text(item.get("name"), field)
        if not name or not name_key(name):
            a.fail(field, "err_place_name")
            continue
        if name_key(name) in seen:
            a.fail(field, "err_repeated", name=name)
        seen.add(name_key(name))
        lat = a.number(item.get("lat"), field, low=-90, high=90)
        lon = a.number(item.get("lon"), field, low=-180, high=180)
        if lat is None or lon is None:
            a.fail(field, "err_place_point")
            continue
        if not (south <= lat <= north and west <= lon <= east):
            a.fail(field, "err_place_outside")
        place: dict[str, Any] = {"name": name, "lat": lat, "lon": lon}
        for key in PLACE_LIMITS:
            value = a.number(item.get(key), field, low=0.1)
            if value is not None:
                place[key] = value
        if region.transit is None or "max_walk_to_stop_m" not in place:
            place.pop("max_transit_minutes", None)
        place["required"] = item.get("required") is True
        if place["required"] and not {"max_straight_km", "max_walk_to_stop_m"} & set(place):
            a.fail(field, "err_place_limit")
        out.append(place)
    return out


def _neighborhoods(a: _Answers, places: list[dict[str, Any]], other: str) -> dict[str, Any]:
    known = {name_key(p["name"]): p["name"] for p in places}
    only_listed = a.yes("only_listed")
    tiers: list[dict[str, Any]] = []
    owner: dict[str, str] = {}
    labels: set[str] = set()
    catch_all: dict[str, Any] | None = None
    for i, item in enumerate(a.items("tiers")):
        field = f"tiers.{i}"
        label = a.text(item.get("label"), field)
        if not label:
            a.fail(field, "err_tier_label")
            continue
        names = a.names(item.get("neighborhoods") or [], field)
        near = item.get("near_place")
        if near is not None:
            km = a.number(item.get("max_km"), field, low=0.1, required=True)
            if not isinstance(near, str) or name_key(near) not in known:
                a.fail(field, "err_tier_place")
                continue
            tier = {"label": label, "near_place": known[name_key(near)], "max_km": km}
        elif names:
            for name in names:
                if name_key(name) in owner:
                    a.fail(field, "err_repeated", name=name)
                owner[name_key(name)] = label
            tier = {"label": label, "neighborhoods": names}
        elif item.get("rest") is True:
            # Goes last, whatever its place in the form: nothing after it is reached.
            catch_all = catch_all or {"label": label}
            continue
        else:
            continue  # no neighborhood was chosen for it
        if label in labels:
            a.fail(field, "err_repeated", name=label)
        labels.add(label)
        tiers.append(tier)
    if only_listed:
        if not any(t.get("neighborhoods") for t in tiers):
            a.fail("only_listed", "err_only_listed")
    else:
        catch_all = catch_all or {"label": other}
        if catch_all["label"] in labels:
            catch_all = {"label": other}
        tiers.append(catch_all)
    excluded = a.names(a.form.get("excluded") or [], "excluded")
    for name in excluded:
        if name_key(name) in owner:
            a.fail("excluded", "err_excluded", name=name)
    return {"only_listed": only_listed, "tiers": tiers, "excluded": excluded}


def _flood(a: _Answers, region: Region) -> dict[str, Any]:
    if not region.flood_layers:
        return {"enabled": False}
    enabled = a.yes("flood_enabled")
    asked = a.form.get("flood_maps")
    maps: dict[str, dict[str, Any]] = {}
    for layer in region.flood_layers:
        spec = asked.get(layer) if isinstance(asked, dict) else None
        if not isinstance(spec, dict):
            continue
        meters = a.number(spec.get("min_distance_m"), f"flood.{layer}", required=True)
        maps[layer] = {"min_distance_m": meters, "required": spec.get("required") is not False}
    if enabled and not maps:
        a.fail("flood_enabled", "err_flood_maps")
    # Turned off, the choice of maps stays in the file for when it is turned on again.
    return {"enabled": enabled, **({"maps": maps} if maps else {})}


def points(asked: dict[str, float]) -> dict[str, float]:
    """Points that add up to 100, in proportion. Points that already do are kept."""
    total = sum(asked.values())
    if abs(total - 100) < 1e-9:
        return {k: v for k, v in asked.items() if v > 0}
    shares = {k: 100 * v / total for k, v in asked.items() if v > 0}
    out = {k: int(v) for k, v in shares.items()}
    by_fraction = sorted(shares, key=lambda k: out[k] - shares[k])
    for key in by_fraction[: 100 - sum(out.values())]:
        out[key] += 1
    return {k: v for k, v in out.items() if v > 0}


def _weights(a: _Answers, doc: dict[str, Any]) -> dict[str, float]:
    """The criteria that can count in this search, scaled to 100 points."""
    asked = a.form.get("weights")
    asked = asked if isinstance(asked, dict) else {}
    usable = {
        "access": any("max_straight_km" in p or "max_walk_to_stop_m" in p for p in doc["places"]),
        "flood": doc["flood"]["enabled"],
        "condo_fee": "max_condo_fee" in doc["filters"],
        # The tier added for whoever chose none says nothing; one asked for does.
        "neighborhood": len(doc["neighborhoods"]["tiers"]) > 1
        or doc["neighborhoods"]["only_listed"]
        or any(t.get("rest") is True for t in a.items("tiers")),
    }
    chosen: dict[str, float] = {}
    for name in SCORE_CRITERIA:
        value = a.number(asked.get(name, 0), "weights", high=100, required=True)
        if value and usable.get(name, True):
            chosen[name] = int(value) if value == int(value) else value
    if not chosen:
        a.fail("weights", "err_weights")
        return {}
    return points(chosen)


def document(
    form: dict[str, Any], region: Region, old: dict[str, Any], language: str
) -> dict[str, Any]:
    """The search file for these answers, over the ``old`` one. Raises FormError."""
    a = _Answers(form)
    mode = form.get("mode")
    if mode not in MODES:
        raise FormError([{"field": "mode", "key": "err_choose"}])
    doc = copy.deepcopy(old)
    name = a.text(form.get("name"), "name")
    if not name:
        a.fail("name", "err_required")
    doc["search"] = {"name": name, "mode": mode, "region": region.id}
    doc["filters"] = _filters(a, mode, dict(doc.get("filters") or {}))
    source = form.get("price_source")
    kept = dict(doc.get("price_reference") or {})
    if mode == "buy" and region.sales is not None and source == "sales":
        if kept.get("source") != "sales":
            kept = {"source": "sales", "months": 18, "min_samples": 5}
        doc["price_reference"] = kept
    else:
        doc["price_reference"] = {"source": "listings"}
    doc["places"] = _places(a, region)
    doc["neighborhoods"] = _neighborhoods(a, doc["places"], TEXTS[language]["label_other"])
    doc["flood"] = _flood(a, region)
    doc["scoring"] = {"weights": _weights(a, doc)}
    sites = form.get("sources")
    # A site the region no longer offers this mode for stays out.
    doc["sources"] = [
        s for s in usable_sites(region, mode) if isinstance(sites, list) and s in sites
    ]
    if not doc["sources"]:
        a.fail("sources", "err_choose")
    for section, key in (("http", "max_requests_per_site"), ("read", "max_pages_per_site")):
        value = a.number(form.get(key), key, low=1, high=5000, required=True, whole=True)
        doc[section] = {**(doc.get(section) or {}), key: value}
    sheet = a.text(form.get("google_sheet_id"), "google_sheet_id")
    if sheet:
        parsed = parse_sheet(sheet)
        if parsed is None:
            a.fail("google_sheet_id", "err_sheet")
        sheet = parsed
    doc["output"] = {**(doc.get("output") or {}), "google_sheet_id": sheet}
    if a.problems:
        raise FormError(a.problems)
    return doc


# --- saving -----------------------------------------------------------------------------


def _checked(folder: Path, doc: dict[str, Any], regions: Path, language: str) -> Path:
    """The document in a temporary file next to its target, accepted by the loader."""
    text = TEXTS[language]["header"] + yaml.safe_dump(
        tidy(doc), allow_unicode=True, sort_keys=False
    )
    fd, name = tempfile.mkstemp(dir=folder, prefix=".search.", suffix=".tmp")
    draft = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        load_config(draft, regions)
    except ConfigError as exc:
        draft.unlink()
        raise FormError([{"field": "", "key": "raw", "text": p} for p in exc.problems]) from exc
    except BaseException:
        draft.unlink(missing_ok=True)
        raise
    return draft


def create(
    folder: Path, form: dict[str, Any], region: Region, language: str, *, data: Path = Path("data")
) -> Path:
    """Write a new search, in a file and a data folder of its own. Never overwrites."""
    doc = document(form, region, {}, language)
    mode, slug = doc["search"]["mode"], _slug(doc["search"]["name"])
    number = 1
    while True:
        ending = slug if number == 1 else f"{slug}-{number}"
        target, own = folder / f"local-{ending}.yaml", data / "searches" / ending
        if not target.exists() and not own.exists():
            break
        number += 1
    doc["data_dir"], doc["layers_dir"] = own.as_posix(), (data / "layers").as_posix()
    doc["output"] = {
        **doc["output"],
        "credentials_env": "GOOGLE_APPLICATION_CREDENTIALS",
        "xlsx_path": (own / "output.xlsx").as_posix(),
        "tab": TEXTS[language]["tab_" + mode],
        "language": language,
    }
    draft = _checked(folder, doc, folder / "regions", language)
    try:
        os.link(draft, target)  # refuses, rather than overwrites, an existing file
    except FileExistsError as exc:
        raise Conflict(target.name) from exc
    except OSError:  # no hard links on this file system
        if target.exists():
            raise Conflict(target.name) from None
        shutil.copyfile(draft, target)
    finally:
        draft.unlink(missing_ok=True)
    return target


def update(
    path: Path,
    form: dict[str, Any],
    region: Region,
    language: str,
    *,
    version: str,
    now: Callable[[], datetime] = datetime.now,
) -> Path:
    """Rewrite a search with the form's answers and return the copy kept of the
    previous version. ``version`` is the one the form was opened from."""
    if version_of(path) != version:
        raise Conflict(path.name)
    old = yaml.safe_load(path.read_text(encoding="utf-8"))
    search = old["search"]
    if form.get("mode") != search["mode"] or region.id != search["region"]:
        # Its data folder holds listings of that kind and of that city.
        raise FormError([{"field": "mode", "key": "err_fixed"}])
    doc = document(form, region, old, language)
    draft = _checked(path.parent, doc, path.parent / "regions", language)
    try:
        folder = path.parent / BACKUPS
        folder.mkdir(exist_ok=True)
        stamp = now().strftime("%Y%m%d-%H%M%S-%f")
        backup = folder / f"{path.stem}.{stamp}.yaml"
        shutil.copy2(path, backup)
        os.replace(draft, path)
    finally:
        draft.unlink(missing_ok=True)
    return backup
