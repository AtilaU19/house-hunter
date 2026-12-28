"""What the browser page shows: regions and results as plain JSON. Read-only."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from househunter.config import Config, Region
from househunter.layers import LayerError
from househunter.mapcode import menu_name
from househunter.places import (
    display_name,
    flood_file,
    layers_dir,
    neighborhoods_name,
    read_neighborhoods,
)
from househunter.searchform import usable_sites
from househunter.sheet import address, failures, label, line_text, properties
from househunter.state import StateStore

# Coordinates in the page: about 10 cm.
_DIGITS = 6


def neighborhood_names(region: Region, folder: Path) -> list[str] | None:
    """The official names, or None while the layer was not downloaded."""
    if not region.neighborhoods:
        return []
    path = folder / neighborhoods_name(region.id)
    if not path.exists():
        return None
    field = str(region.neighborhoods["name_field"])
    try:
        features = read_neighborhoods(path, region.neighborhoods)
    except (LayerError, OSError):
        return None
    names = {str(f.attributes.get(field) or "").strip() for f in features} - {""}
    return sorted({display_name(n) for n in names})


def city_name(region: Region) -> str:
    """The city and its state: the page is only about Brazil, so the country says nothing."""
    return region.name.removesuffix(", Brazil")


def region_view(region: Region, folder: Path, language: str) -> dict[str, Any]:
    return {
        "id": region.id,
        "name": city_name(region),
        "bbox": list(region.bbox),
        "sites": {mode: usable_sites(region, mode) for mode in ("rent", "buy")},
        "flood_maps": [
            {
                "id": layer.id,
                "name": layer.shown(language),
                "min_distance_m": layer.default_min_distance_m,
                "usual": layer.default,
            }
            for layer in region.flood_layers.values()
        ],
        "has_sales": region.sales is not None,
        "has_transit": region.transit is not None,
        "has_neighborhoods": bool(region.neighborhoods),
        "neighborhoods": neighborhood_names(region, folder),
        "attribution": list(region.attribution),
    }


def _property(cfg: Config, item: Any, language: str) -> dict[str, Any]:
    entry, here, features = item.entry, item.listing, item.features
    result = entry["result"]
    return {
        "id": entry["group_id"],
        "position": entry["position"],
        "score": result["score"],
        "points": result.get("components") or {},
        "passes": result["passes"] and not entry["capped"],
        "tier": result["tier"],
        "neighborhood": item.neighborhood,
        "neighborhood_listing": (here.neighborhood or "").strip() or None,
        "address": address(here),
        "type": here.property_type,
        "price": here.rent if cfg.mode == "rent" else here.sale_price,
        "condo_fee": here.condo_fee,
        "property_tax": here.property_tax,
        "other_fees": here.other_fees,
        "total": result["monthly_total"] if result["total_complete"] else None,
        "area": here.area_m2,
        "price_per_m2": result.get("price_per_m2"),
        "reference_per_m2": result.get("reference_per_m2"),
        "discount": result.get("discount"),
        "bedrooms": here.bedrooms,
        "bedrooms_text": features.get("bedrooms_stated"),
        "bathrooms": here.bathrooms,
        "parking": here.parking_spaces,
        "floor": features.get("floor"),
        "elevator": features.get("elevator"),
        "furnished": features.get("furnished"),
        "pets": features.get("pets"),
        "flood": item.flood,
        "access_km": result.get("access_km") or {},
        "transit": {
            name: line_text(line, language) for name, line in (result.get("transit") or {}).items()
        },
        "to_confirm": [label(t, language) for t in result["to_confirm"]],
        "failures": failures(entry, language),
        "site": here.source,
        "link": here.url,
        "others": [{"site": o.source, "link": o.url} for o in item.others],
        "lat": None if here.lat is None else round(here.lat, _DIGITS),
        "lon": None if here.lon is None else round(here.lon, _DIGITS),
    }


def _last_runs(cfg: Config, store: StateStore) -> list[dict[str, Any]]:
    """The last collection of each site of the search."""
    last: dict[str, dict[str, Any]] = {}
    for run in store.runs(200):
        if run.source in cfg.sources and run.source not in last:
            last[run.source] = {
                "site": run.source,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "complete": run.complete,
                "note": run.note,
                "seen": sum(v for k, v in run.counts.items() if k != "gone"),
                "new": run.counts.get("new", 0),
                "price_changed": run.counts.get("price_changed", 0),
                "gone": run.counts.get("gone", 0),
            }
    return [last[s] for s in cfg.sources if s in last]


def results_view(cfg: Config, language: str, *, failing: bool = False) -> dict[str, Any]:
    """The last results of a search: the properties that pass or, with ``failing``,
    the ones that do not. Nothing is created when the search never ran."""
    path = cfg.data_dir / "state.sqlite"
    view: dict[str, Any] = {
        "computed_at": None,
        "outdated": False,
        "total": 0,
        "passing": 0,
        "properties": [],
        "runs": [],
        "mode": cfg.mode,
        "tiers": [t.label for t in cfg.tiers],
        "weights": cfg.weights,
        "places": [{"name": p.name, "lat": p.lat, "lon": p.lon} for p in cfg.places],
        "flood_maps": [
            {
                "id": k,
                "name": cfg.region.flood_layers[k].shown(language),
                "min_distance_m": m.min_distance_m,
                "required": m.required,
                "drawable": flood_file(cfg).exists(),
            }
            for k, m in (cfg.flood_maps.items() if cfg.flood_enabled else ())
        ],
        "bbox": list(cfg.region.bbox),
        "attribution": list(cfg.region.attribution),
        "has_sheet": Path(cfg.output.xlsx_path).is_file(),
        "tab": cfg.output.tab,
        "map_menu": menu_name(cfg),
        "google_sheet_id": cfg.output.google_sheet_id,
    }
    if not path.exists():
        return view
    with StateStore(path) as store:
        view["runs"] = _last_runs(cfg, store)
        for item in properties(cfg, store):
            passes = item.entry["result"]["passes"] and not item.entry["capped"]
            view["total"] += 1
            view["passing"] += passes
            view["computed_at"] = item.entry["computed_at"]
            if passes != failing:
                view["properties"].append(_property(cfg, item, language))
    if view["computed_at"] is not None:
        computed = datetime.fromisoformat(view["computed_at"]).timestamp()
        # Stored in whole seconds.
        view["outdated"] = cfg.path.stat().st_mtime > computed + 1
    return view


__all__ = ["layers_dir", "neighborhood_names", "region_view", "results_view"]
