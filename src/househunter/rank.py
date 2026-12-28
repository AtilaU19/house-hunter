"""The score step (stage 6): one result per property, ranked.

For every group of listings that are the same property (stage 4), each listing
is evaluated with what is known about it (search results and page, features,
official neighborhood, flood distances); the listing that passes the filters
with the best score represents the property, and the others are kept as its
other links. At most ``dedup.max_per_building`` properties of one building
stay in the ranking; the rest are marked as capped. Results replace the
previous ones as a whole.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from househunter.config import Config
from househunter.dedup_step import run_dedup
from househunter.models import Listing
from househunter.places import name_key
from househunter.read import current, measured
from househunter.scoring import Candidate, DirectLine, ScoreResult, evaluate
from househunter.state import StateStore

# Listings needed in a neighborhood before its median R$/m² is a reference.
MIN_REFERENCE_SAMPLES = 5


def _unit_price(listing: Listing, mode: str) -> float | None:
    price = listing.rent if mode == "rent" else listing.sale_price
    if price is None or not listing.area_m2:
        return None
    return price / listing.area_m2


def price_references(listings: list[tuple[Listing, str | None]], mode: str) -> dict[str, float]:
    """Median R$/m² per official neighborhood, from the active listings with a
    stated price and area; only neighborhoods with enough samples."""
    by_place: dict[str, list[float]] = {}
    for listing, neighborhood in listings:
        unit = _unit_price(listing, mode)
        if neighborhood and unit is not None:
            by_place.setdefault(neighborhood, []).append(unit)
    return {
        place: statistics.median(values)
        for place, values in by_place.items()
        if len(values) >= MIN_REFERENCE_SAMPLES
    }


def sales_references(store: StateStore, neighborhoods: set[str]) -> dict[str, float]:
    """R$/m² from the stored real-sale references, keyed by the official name of
    each neighborhood (matched by name_key, so accents and abbreviations do not matter)."""
    stored = store.price_references()
    out: dict[str, float] = {}
    for name in neighborhoods:
        ref = stored.get(name_key(name))
        if ref is not None:
            out[name] = ref["price_per_m2"]
    return out


def candidate(
    listing: Listing,
    details: dict[str, Any] | None,
    location: dict[str, Any] | None,
    flood: dict[str, float | None],
    references: dict[str, float],
    mode: str,
    transit: dict[str, DirectLine | None] | None = None,
) -> Candidate:
    features = (details or {}).get("features") or {}
    if details is None:
        text = "not read"
    else:
        text = "read" if (details.get("description") or "").strip() else "empty"
    neighborhood = location.get("neighborhood") if location else None
    return Candidate(
        key=listing.key,
        mode=mode,
        rent=listing.rent,
        sale_price=listing.sale_price,
        condo_fee=listing.condo_fee,
        property_tax=listing.property_tax,
        other_fees=listing.other_fees,
        area_m2=listing.area_m2,
        bedrooms=listing.bedrooms,
        bedrooms_stated=features.get("bedrooms_stated"),
        bedroom_doubts=tuple(features.get("bedroom_doubts") or ()),
        bathrooms=listing.bathrooms,
        parking_spaces=listing.parking_spaces,
        property_type=listing.property_type,
        neighborhood=neighborhood,
        lat=listing.lat,
        lon=listing.lon,
        flood_m=flood or None,  # no rows: unknown
        elevator=features.get("elevator"),
        floor=features.get("floor"),
        renovated=features.get("renovated"),
        price_per_m2_reference=references.get(neighborhood) if neighborhood else None,
        text=text,
        transit=transit or {},
    )


def direct_lines(cfg: Config, store: StateStore, listing: Listing) -> dict[str, DirectLine | None]:
    """The stored direct line to each place, only when it was computed for the
    listing's current coordinates and the place as configured now. A region
    without a schedule has none, even if one was stored before."""
    out: dict[str, DirectLine | None] = {}
    if cfg.region.transit is None or listing.lat is None or listing.lon is None:
        return out
    stored = store.transit(listing.key)
    for p in cfg.places:
        data = stored.get(p.name)
        if data is None or data["place"] != [p.lat, p.lon, p.max_walk_to_stop_m]:
            continue
        lat, lon = data["home"]
        if abs(lat - listing.lat) >= 1e-7 or abs(lon - listing.lon) >= 1e-7:
            continue
        option = data["option"]
        out[p.name] = option and DirectLine(
            route=option["route"],
            stop=option["stop"],
            walk_m=option["walk_m"],
            total_min=option["total_min"],
        )
    return out


@dataclass(frozen=True)
class Ranked:
    group_id: str
    key: str  # representative listing
    members: tuple[str, ...]
    building: str
    result: ScoreResult
    capped: bool  # beyond max_per_building in its building


def _order(item: tuple[str, ScoreResult]) -> tuple:
    key, result = item
    total = result.monthly_total if result.monthly_total is not None else float("inf")
    return (not result.passes, -result.score, total, key)


@dataclass(frozen=True)
class Known:
    """What the store says about every active listing, as the score sees it."""

    listings: dict[str, Listing]  # the search results, filled in from the stored page
    details: dict[str, Any]  # the stored page (None when never read)
    locations: dict[str, Any]  # only those measured for the current coordinates
    groups: list[dict[str, Any]]  # stored groups plus one group per ungrouped listing
    references: dict[str, float]  # R$/m² per neighborhood, one sample per property
    ungrouped: int  # listings collected after the last dedup


def known(cfg: Config, store: StateStore) -> Known:
    listings = {x.key: x for x in store.active()}
    merged: dict[str, Listing] = {}
    details: dict[str, Any] = {}
    locations: dict[str, Any] = {}
    for key, listing in listings.items():
        details[key] = store.details(key)
        merged[key] = current(listing, details[key], cfg.region.bbox)
        location = store.location(key)
        # Only what was measured for the current coordinates counts.
        locations[key] = location if measured(merged[key], location) else None
    groups = store.groups()
    grouped = {k for g in groups for k in g["keys"]}
    # Listings collected after the last dedup are properties of their own.
    groups += [{"id": k, "keys": [k], "building": k} for k in sorted(set(listings) - grouped)]
    if cfg.price_reference.source == "sales":
        references = sales_references(
            store,
            {loc["neighborhood"] for loc in locations.values() if loc and loc["neighborhood"]},
        )
    else:
        # One sample per property: the same flat listed on three sites counts once.
        references = price_references(
            [
                (merged[k], (locations[k] or {}).get("neighborhood"))
                for k in (next((m for m in g["keys"] if m in merged), None) for g in groups)
                if k is not None
            ],
            cfg.mode,
        )
    return Known(
        listings=merged,
        details=details,
        locations=locations,
        groups=groups,
        references=references,
        ungrouped=len(set(listings) - grouped),
    )


def evaluation(
    cfg: Config, store: StateStore, data: Known, key: str, *, trust_site: bool = False
) -> ScoreResult:
    """One active listing evaluated with what is known about it. ``trust_site``
    takes the neighborhood the site states while the official one was not
    calculated: a guess, only for choosing which pages to read first."""
    merged, location = data.listings[key], data.locations[key]
    if trust_site and location is None and merged.neighborhood:
        stated = name_key(merged.neighborhood)
        official = next((n for n in data.references if name_key(n) == stated), None)
        location = {"neighborhood": official or merged.neighborhood}
    flood = store.flood(key) if measured(merged, location) else {}
    return evaluate(
        candidate(
            merged,
            data.details[key],
            location,
            flood,
            data.references,
            cfg.mode,
            direct_lines(cfg, store, merged),
        ),
        cfg,
    )


def rank(cfg: Config, store: StateStore) -> tuple[list[Ranked], int]:
    """Every property ranked, and how many active listings had no group yet."""
    data = known(cfg, store)
    ranked: list[Ranked] = []
    for group in data.groups:
        evaluated = []
        for key in group["keys"]:
            if key not in data.listings:
                continue
            evaluated.append((key, evaluation(cfg, store, data, key)))
        if not evaluated:
            continue
        best_key, best = min(evaluated, key=_order)
        ranked.append(
            Ranked(
                group["id"],
                best_key,
                tuple(sorted(k for k, _ in evaluated)),
                group["building"],
                best,
                capped=False,
            )
        )
    ranked.sort(key=lambda r: _order((r.key, r.result)))
    per_building: dict[str, int] = {}
    final = []
    for item in ranked:
        capped = False
        if item.result.passes:
            seen = per_building.get(item.building, 0)
            capped = seen >= cfg.max_per_building
            per_building[item.building] = seen + (0 if capped else 1)
        final.append(
            Ranked(item.group_id, item.key, item.members, item.building, item.result, capped)
        )
    return final, data.ungrouped


@dataclass(frozen=True)
class ScoreOutcome:
    properties: int
    passing: int
    capped: int
    ungrouped: int

    def message(self) -> str:
        text = (
            f"{self.properties} properties scored; {self.passing} pass the filters"
            f" ({self.capped} left out by the per-building limit)"
        )
        if self.ungrouped:
            text += f"; {self.ungrouped} listings are new since the last dedup (run dedup)"
        return text


def run_score(
    cfg: Config, *, store: StateStore | None = None, report: Callable[[str], None] = print
) -> ScoreOutcome:
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    try:
        store.claim_mode(cfg.mode)
        grouped = {k for g in store.groups() for k in g["keys"]}
        if any(x.key not in grouped for x in store.active()):
            # New listings would escape the per-building limit: group them first.
            report("new listings since the last dedup: running dedup first")
            run_dedup(cfg, store=store, report=report)
        measured_maps = store.flood_layers()
        missing = [m for m in cfg.flood_maps if m not in measured_maps]
        # Without any coordinates there is nothing to measure.
        located = (store.location(x.key) or {} for x in store.active())
        if cfg.flood_enabled and missing and any(loc.get("lat") is not None for loc in located):
            report(
                f"no distance measured to {', '.join(missing)}: run house-hunter flood "
                "(until then the flood distance is to confirm)"
            )
        ranked, ungrouped = rank(cfg, store)
        store.replace_results(
            [
                {
                    "group_id": r.group_id,
                    "key": r.key,
                    "members": list(r.members),
                    "building": r.building,
                    "capped": r.capped,
                    "position": position,
                    "result": {
                        "passes": r.result.passes,
                        "failures": list(r.result.failures),
                        "to_confirm": list(r.result.to_confirm),
                        "score": r.result.score,
                        "components": r.result.components,
                        "tier": r.result.tier,
                        "monthly_total": r.result.monthly_total,
                        "total_complete": r.result.total_complete,
                        "access_km": r.result.access_km,
                        "transit": {
                            name: None if line is None else asdict(line)
                            for name, line in r.result.transit.items()
                        },
                        "price_per_m2": r.result.price_per_m2,
                        "reference_per_m2": r.result.reference_per_m2,
                        "discount": r.result.discount,
                    },
                }
                for position, r in enumerate(ranked, 1)
            ]
        )
        passing = [r for r in ranked if r.result.passes and not r.capped]
        outcome = ScoreOutcome(
            len(ranked), len(passing), sum(1 for r in ranked if r.capped), ungrouped
        )
        report(outcome.message())
        for r in passing[:10]:
            report(f"  {r.result.score:5.1f}  {r.key}  ({r.result.tier or '?'})")
        return outcome
    finally:
        if own_store:
            store.close()
