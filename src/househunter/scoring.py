"""Filters and score of one property (stage 6). Pure: no I/O.

A filter fails only on a stated value that breaks the rule; an unknown value
never fails a filter and is reported as "to confirm" instead. Every point of
the score comes from a stated value; an unknown value earns no points for its
criterion and is flagged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from househunter.config import Config, Place
from househunter.places import name_key


@dataclass(frozen=True)
class Candidate:
    """One property as the score sees it (built by the score step)."""

    key: str  # the listing chosen to represent the property
    mode: str  # "rent" | "buy"
    # Prices (None = not informed). Rent mode uses rent + fees; buy mode uses sale_price.
    rent: float | None
    sale_price: float | None
    condo_fee: float | None
    property_tax: float | None  # monthly
    other_fees: float | None  # monthly
    area_m2: float | None
    bedrooms: int | None  # as the site states it
    bedrooms_stated: int | None  # "N dormitórios" in the text (features)
    bedroom_doubts: tuple[str, ...]
    bathrooms: int | None
    parking_spaces: int | None
    property_type: str | None
    neighborhood: str | None  # official, from the coordinates (None = unknown)
    lat: float | None
    lon: float | None
    flood_m: dict[str, float | None] | None  # layer -> meters (None = beyond range); None = unknown
    elevator: bool | None
    floor: int | None
    renovated: bool | None
    price_per_m2_reference: float | None  # R$/m² of comparable listings (same neighborhood)
    # The listing text: "read", "empty" (the page had none) or "not read".
    # Without it, what only the text can tell (bedrooms in words, elevator,
    # floor, renovation) is one note, not one note each.
    text: str


@dataclass(frozen=True)
class ScoreResult:
    passes: bool  # no stated value breaks a filter
    failures: tuple[str, ...]  # filters broken by stated values (English, short)
    to_confirm: tuple[str, ...]  # filters or criteria that depend on unknown values
    score: float  # 0-100, sum of components
    components: dict[str, float]  # criterion -> points earned
    tier: str | None  # label of the first matching neighborhood tier, None if unknown
    monthly_total: float | None  # rent mode: rent + condo + tax + other fees, None if rent unknown
    total_complete: bool  # every part of the monthly total is stated
    access_km: dict[str, float | None] = field(default_factory=dict)  # place -> straight km


EARTH_RADIUS_KM = 6371.0088
BUDGET_FULL_SHARE = 0.75  # monthly total at or below 75% of the budget: full points
PRICE_FULL_SHARE = 0.8  # price per m² at or below 80% of the reference: full points
RENT_ZERO_SHARE = 1.2  # rent per m² at or above 120% of the reference: no points
BUY_ZERO_SHARE = 1.0  # sale price per m² at or above the reference: no points
ACCESS_ZERO_FACTOR = 3.0  # access points reach zero at 3 x max_straight_km
CONDO_FULL_SHARE = 0.5  # condo fee at or below half of the limit: full points
LOW_FLOOR = 2
EXTRA_BATHROOM = 2


@dataclass
class _Notes:
    failures: list[str] = field(default_factory=list)
    to_confirm: list[str] = field(default_factory=list)

    def fail(self, label: str) -> None:
        if label not in self.failures:
            self.failures.append(label)

    def confirm(self, label: str) -> None:
        if label not in self.to_confirm:
            self.to_confirm.append(label)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def _ramp(value: float, full_at: float, zero_at: float) -> float:
    """1 at or before full_at, 0 at or after zero_at, linear in between.

    Works in both directions: a lower value is better when zero_at > full_at.
    When the two points coincide the result is a step.
    """
    if value <= full_at:
        return 1.0
    if zero_at <= full_at or value >= zero_at:
        return 0.0
    return (zero_at - value) / (zero_at - full_at)


def _monthly_total(c: Candidate) -> tuple[float | None, bool]:
    """(rent + fees, every part stated) in rent mode; the total is None without rent."""
    if c.rent is None:
        return None, False
    fees = (c.condo_fee, c.property_tax, c.other_fees)
    total = c.rent + sum(v or 0.0 for v in fees)
    return total, all(v is not None for v in fees)


def _place(cfg: Config, name: str) -> Place | None:
    key = name_key(name)
    for p in cfg.places:
        if name_key(p.name) == key:
            return p
    return None


def _km_to(c: Candidate, place: Place) -> float | None:
    if c.lat is None or c.lon is None:
        return None
    return _haversine_km(c.lat, c.lon, place.lat, place.lon)


def _filter_budget(cfg: Config, c: Candidate, n: _Notes, total: float | None, complete: bool):
    budget = cfg.filters.max_monthly_total
    if budget is None:
        return
    if total is not None and total > budget:
        n.fail("monthly total above budget")
    elif c.rent is None:
        n.confirm("rent")
    elif not complete:
        n.confirm("monthly total (fees not informed)")


def _price_ceiling(c: Candidate, cfg: Config) -> float | None:
    f = cfg.filters
    if c.parking_spaces is not None and c.parking_spaces >= 1 and f.max_price_with_parking:
        return f.max_price_with_parking
    return f.max_price


def _filter_buy(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    ceiling = _price_ceiling(c, cfg)
    if ceiling is not None:
        # With parking unknown, the higher "with parking" ceiling may apply: a
        # price between the two ceilings is to confirm, not a failure.
        highest = max(x for x in (f.max_price, f.max_price_with_parking) if x is not None)
        if c.sale_price is None:
            n.confirm("price")
        elif c.parking_spaces is None and c.sale_price <= highest:
            if c.sale_price > ceiling:
                n.confirm("price (parking not informed)")
        elif c.sale_price > ceiling:
            n.fail("price above budget")
    limit = cfg.filters.max_condo_fee
    if limit is not None:
        if c.condo_fee is None:
            n.confirm("condo fee")
        elif c.condo_fee > limit:
            n.fail("condo fee above limit")


def _filter_rooms(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    if c.bedrooms is None:
        n.confirm("bedrooms")
    elif c.bedrooms < f.min_bedrooms:
        n.fail("too few bedrooms")
    if c.bedrooms_stated is not None and c.bedrooms_stated < f.min_bedrooms:
        n.fail("text states fewer bedrooms")
    text_differs = c.bedrooms is not None and (
        c.bedrooms_stated is None or c.bedrooms_stated != c.bedrooms
    )
    if c.text != "read":
        n.confirm(f"listing text ({c.text})")
    elif c.bedroom_doubts or text_differs:
        n.confirm("bedrooms (text does not confirm)")
    if c.bathrooms is None:
        n.confirm("bathrooms")
    elif c.bathrooms < f.min_bathrooms:
        n.fail("too few bathrooms")


def _filter_size_and_type(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    required = None
    if c.bedrooms is not None and c.bedrooms in f.min_area_m2_by_bedrooms:
        required = f.min_area_m2_by_bedrooms[c.bedrooms]
    else:
        required = f.min_area_m2
    if required is not None:
        if c.area_m2 is None:
            n.confirm("area")
        elif c.area_m2 < required:
            n.fail("area below minimum")
    if c.property_type is None:
        n.confirm("property type")
    elif c.property_type not in f.property_types:
        n.fail("property type")
    if f.require_parking:
        if c.parking_spaces is None:
            n.confirm("parking")
        elif c.parking_spaces == 0:
            n.fail("no parking")


def _filter_location(cfg: Config, c: Candidate, n: _Notes, access_km: dict) -> None:
    if cfg.excluded_neighborhoods:
        if c.neighborhood is None:
            n.confirm("neighborhood")
        elif name_key(c.neighborhood) in {name_key(x) for x in cfg.excluded_neighborhoods}:
            n.fail("excluded neighborhood")
    for p in cfg.places:
        if not p.required:
            continue
        km = access_km[p.name]
        if km is None:
            n.confirm(f"access to {p.name}")
        elif p.max_straight_km is None or km > p.max_straight_km:
            n.confirm(f"access to {p.name} (transit not evaluated)")


def _filter_flood(cfg: Config, c: Candidate, n: _Notes) -> None:
    if not cfg.flood_enabled:
        return
    if c.flood_m is None:
        n.confirm("flood distance")
        return
    for layer, minimum in cfg.flood_min_distance_m.items():
        if layer not in c.flood_m:
            n.confirm("flood distance")
            continue
        dist = c.flood_m[layer]
        if dist is not None and dist < minimum:
            n.fail(f"near flood area ({layer})")


def _tier_condition(c: Candidate, cfg: Config, tier) -> bool | None:
    """True / False, or None when the condition cannot be evaluated (unknown value)."""
    if tier.neighborhoods:
        if c.neighborhood is None:
            return None
        return name_key(c.neighborhood) in {name_key(x) for x in tier.neighborhoods}
    if tier.near_place is not None:
        place = _place(cfg, tier.near_place)
        km = None if place is None else _km_to(c, place)
        if km is None:
            return None
        return tier.max_km is not None and km <= tier.max_km
    return True


def _match_tier(c: Candidate, cfg: Config) -> tuple[int | None, bool]:
    """(index of the first matching tier, whether a tier before it was skipped as unknown)."""
    skipped = False
    for i, tier in enumerate(cfg.tiers):
        result = _tier_condition(c, cfg, tier)
        if result is None:
            skipped = True
        elif result:
            return i, skipped
    return None, skipped


def _fraction(
    key: str,
    c: Candidate,
    cfg: Config,
    n: _Notes,
    *,
    total: float | None,
    complete: bool,
    tier_index: int | None,
    tier_uncertain: bool,
    access_km: dict[str, float | None],
) -> float:
    """Share (0-1) of the weight earned by one criterion; notes what is unknown."""
    f = cfg.filters
    rent_mode = cfg.mode == "rent"
    price = c.rent if rent_mode else c.sale_price
    if key == "budget":
        if c.rent is None:
            n.confirm("rent")
            return 0.0
        if not complete:
            n.confirm("monthly total (fees not informed)")
            return 0.0
        if f.max_monthly_total is None:
            return 0.0
        return _ramp(total, BUDGET_FULL_SHARE * f.max_monthly_total, f.max_monthly_total)
    if key == "neighborhood":
        if tier_uncertain:
            n.confirm("neighborhood tier")
            return 0.0
        if tier_index is None:
            return 0.0
        count = len(cfg.tiers)
        if count == 1:
            return 1.0
        return (count - 1 - tier_index) / (count - 1)
    if key == "access":
        scored = [p for p in cfg.places if p.max_straight_km is not None]
        if not scored:
            # No place to measure: the same points for every property (a
            # property of the configuration, not of the listing).
            return 1.0
        shares = []
        for p in scored:
            km = access_km[p.name]
            if km is None:
                n.confirm(f"access to {p.name}")
                shares.append(0.0)
            else:
                m = p.max_straight_km
                shares.append(_ramp(km, m, ACCESS_ZERO_FACTOR * m))
        return sum(shares) / len(shares)
    if key in ("price_per_m2", "discount"):
        zero = RENT_ZERO_SHARE if key == "price_per_m2" else BUY_ZERO_SHARE
        ref = c.price_per_m2_reference
        if price is None or c.area_m2 is None or c.area_m2 <= 0 or ref is None or ref <= 0:
            n.confirm("price per m2")
            return 0.0
        return _ramp(price / c.area_m2, PRICE_FULL_SHARE * ref, zero * ref)
    if key == "parking":
        if c.parking_spaces is None:
            n.confirm("parking")
            return 0.0
        return 1.0 if c.parking_spaces >= 1 else 0.0
    if key == "extra_bathroom":
        if c.bathrooms is None:
            n.confirm("bathrooms")
            return 0.0
        return 1.0 if c.bathrooms >= EXTRA_BATHROOM else 0.0
    if key == "elevator_or_low_floor":
        if c.elevator is True or (c.floor is not None and c.floor <= LOW_FLOOR):
            return 1.0
        if c.elevator is False and c.floor is not None:
            return 0.0
        if c.text == "read":  # otherwise the "listing text" note says it
            n.confirm("elevator or floor")
        return 0.0
    if key == "condo_fee":
        if c.condo_fee is None:
            n.confirm("condo fee")
            return 0.0
        if f.max_condo_fee is None:
            return 0.0  # the configuration requires max_condo_fee with this weight
        return _ramp(c.condo_fee, CONDO_FULL_SHARE * f.max_condo_fee, f.max_condo_fee)
    if key == "condition":
        if c.renovated is True:
            return 1.0
        if c.text == "read":  # renovation is never denied by the text, only unstated
            n.confirm("condition")
        return 0.0
    return 0.0


def evaluate(candidate: Candidate, cfg: Config) -> ScoreResult:
    c = candidate
    n = _Notes()
    rent_mode = cfg.mode == "rent"
    total, complete = _monthly_total(c) if rent_mode else (None, False)
    access_km = {p.name: _km_to(c, p) for p in cfg.places}

    if rent_mode:
        _filter_budget(cfg, c, n, total, complete)
    else:
        _filter_buy(cfg, c, n)
    _filter_rooms(cfg, c, n)
    _filter_size_and_type(cfg, c, n)
    _filter_location(cfg, c, n, access_km)
    _filter_flood(cfg, c, n)

    tier_index, tier_uncertain = _match_tier(c, cfg)
    if tier_uncertain:
        n.confirm("neighborhood tier")
    # A tier reached only because an earlier one could not be checked is not a
    # fact: the tier stays unknown.
    tier = cfg.tiers[tier_index].label if tier_index is not None and not tier_uncertain else None

    components: dict[str, float] = {}
    for key, weight in cfg.weights.items():
        share = _fraction(
            key,
            c,
            cfg,
            n,
            total=total,
            complete=complete,
            tier_index=tier_index,
            tier_uncertain=tier_uncertain,
            access_km=access_km,
        )
        components[key] = round(weight * share, 2)

    return ScoreResult(
        passes=not n.failures,
        failures=tuple(n.failures),
        to_confirm=tuple(n.to_confirm),
        score=round(sum(components.values()), 1),
        components=components,
        tier=tier,
        monthly_total=total,
        total_complete=complete,
        access_km=access_km,
    )
