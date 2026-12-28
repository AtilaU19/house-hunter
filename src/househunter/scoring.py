"""Filters and score of one property (stage 6). Pure: no I/O.

A filter fails only on a stated value that breaks the rule; an unknown value
never fails a filter and is reported as "to confirm" instead. Every point of
the score comes from a stated value; an unknown value earns no points for its
criterion and is flagged.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from househunter.config import Config, FloodMap, Place
from househunter.places import name_key
from househunter.transit import WALK_DETOUR_FACTOR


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
    # place -> the quickest direct line, None when there is none; absent: not evaluated.
    transit: dict[str, DirectLine | None] = field(default_factory=dict)


@dataclass(frozen=True)
class DirectLine:
    """The quickest single vehicle from a property to a place (an estimate)."""

    route: str
    stop: str  # where to board
    walk_m: int  # from home to the boarding stop
    total_min: int  # door to door: walks, average wait and ride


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
    # place -> the quickest direct line, None when there is none; absent: not evaluated.
    transit: dict[str, DirectLine | None] = field(default_factory=dict)
    # R$/m² of the price the mode uses (rent or sale), the reference of the
    # neighborhood and the discount in percent (negative: dearer). None: unknown.
    price_per_m2: float | None = None
    reference_per_m2: float | None = None
    discount: float | None = None


EARTH_RADIUS_KM = 6371.0088
DISCOUNT_TOLERANCE = 1e-9  # a discount exactly at a minimum passes despite float error
BUDGET_FULL_SHARE = 0.75  # monthly total at or below 75% of the budget: full points
PRICE_FULL_SHARE = 0.8  # price per m² at or below 80% of the reference: full points
RENT_ZERO_SHARE = 1.2  # rent per m² at or above 120% of the reference: no points
BUY_ZERO_SHARE = 1.0  # sale price per m² at or above the reference: no points
ACCESS_FULL_MINUTES = 15.0  # a direct trip up to this long gets every access point
ACCESS_ZERO_MINUTES = 45.0  # and none from this long on
ACCESS_ZERO_FACTOR = 3.0  # access points reach zero at 3 x max_straight_km
FLOOD_FULL_FACTOR = 3.0  # flood points are full at 3 x the minimum distance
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


def _price_per_m2(c: Candidate, cfg: Config) -> float | None:
    """R$/m² of the price the mode uses (rent in rent mode, sale price in buy mode)."""
    price = c.rent if cfg.mode == "rent" else c.sale_price
    if price is None or c.area_m2 is None or c.area_m2 <= 0:
        return None
    return price / c.area_m2


def _discount_pct(c: Candidate, cfg: Config) -> float | None:
    """1 - (price per m² / reference per m²), in percent; None when unknown."""
    unit = _price_per_m2(c, cfg)
    ref = c.price_per_m2_reference
    if unit is None or ref is None or ref <= 0:
        return None
    return (1 - unit / ref) * 100


def _filter_discount(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    base = f.min_discount_pct
    if base is None:
        return
    discount = _discount_pct(c, cfg)
    if discount is None:
        n.confirm("price per m2")
        return
    if discount >= base - DISCOUNT_TOLERANCE:
        return
    # Below the minimum. With parking the lower minimum may apply.
    low = f.min_discount_pct_with_parking
    parking = c.parking_spaces
    if low is None or parking == 0:
        n.fail("discount below minimum")
    elif parking is None:
        if discount >= low - DISCOUNT_TOLERANCE:
            n.confirm("discount (parking not informed)")
        else:
            n.fail("discount below minimum")
    elif discount < low - DISCOUNT_TOLERANCE:
        n.fail("discount below minimum")


def _filter_condo(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    limit = f.max_condo_fee
    if limit is None:
        return
    if c.condo_fee is None:
        n.confirm("condo fee")
        return
    if c.condo_fee <= limit:
        return
    exception = f.max_condo_fee_exception
    if exception is None or c.condo_fee > exception:
        n.fail("condo fee above limit")
        return
    # Above the limit but within the exception: parking or a deep enough discount.
    parking_ok = None if c.parking_spaces is None else c.parking_spaces >= 1
    threshold = f.condo_fee_exception_discount_pct
    if threshold is None:
        discount_ok: bool | None = False  # no discount can accept it
    else:
        discount = _discount_pct(c, cfg)
        discount_ok = None if discount is None else discount >= threshold - DISCOUNT_TOLERANCE
    if parking_ok or discount_ok:
        return
    if parking_ok is None or discount_ok is None:
        n.confirm("condo fee (exception not confirmed)")
    else:
        n.fail("condo fee above limit")


def _filter_price(cfg: Config, c: Candidate, n: _Notes) -> None:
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


def _min_area_range(cfg: Config, bedrooms: int | None) -> tuple[float, float]:
    """(smallest, largest) minimum area that can apply; 0 means no minimum. They
    differ only when the bedrooms are unknown and the minimum depends on them."""
    f = cfg.filters
    base = f.min_area_m2 or 0.0
    if bedrooms is not None:
        required = f.min_area_m2_by_bedrooms.get(bedrooms, base)
        return required, required
    possible = [base]
    possible += [v for k, v in f.min_area_m2_by_bedrooms.items() if k >= f.min_bedrooms]
    return min(possible), max(possible)


def _filter_size_and_type(cfg: Config, c: Candidate, n: _Notes) -> None:
    f = cfg.filters
    low, high = _min_area_range(cfg, c.bedrooms)
    if high > 0:
        if c.area_m2 is None or c.area_m2 <= 0:  # a printed 0 is not an area
            n.confirm("area")
        elif c.area_m2 < low:
            n.fail("area below minimum")
        elif c.area_m2 < high:
            n.confirm("area (bedrooms not informed)")
    if c.property_type is None:
        n.confirm("property type")
    elif c.property_type not in f.property_types:
        n.fail("property type")
    if f.require_parking:
        if c.parking_spaces is None:
            n.confirm("parking")
        elif c.parking_spaces == 0:
            n.fail("no parking")


def _filter_listed(cfg: Config, c: Candidate, n: _Notes) -> None:
    """With only_listed: the neighborhood is named by a tier, or a near-place tier holds it."""
    if not cfg.only_listed_neighborhoods:
        return
    if c.neighborhood is not None:
        named = {name_key(x) for t in cfg.tiers for x in t.neighborhoods}
        if name_key(c.neighborhood) in named:
            return
    near = [_tier_condition(c, cfg, t) for t in cfg.tiers if t.near_place is not None]
    if any(r is True for r in near):
        return
    if c.neighborhood is None or any(r is None for r in near):
        n.confirm("neighborhood")
        return
    n.fail("neighborhood not listed")


def _reach(c: Candidate, p: Place, km: float | None) -> tuple[bool | None, float, str]:
    """(whether the property reaches the place, share of the access points, what to
    say when it does not or is unknown). Near enough, or a direct line within the
    walk and the time the configuration accepts, is enough."""
    if km is None:
        return None, 0.0, f"access to {p.name}"
    on_foot_km = (p.max_walk_to_stop_m or 0.0) / WALK_DETOUR_FACTOR / 1000
    if km <= max(p.max_straight_km or 0.0, on_foot_km):
        return True, 1.0, ""
    share = 0.0
    if p.max_straight_km is not None:
        share = _ramp(km, p.max_straight_km, ACCESS_ZERO_FACTOR * p.max_straight_km)
    if p.max_walk_to_stop_m is None:
        return False, share, f"too far from {p.name}"
    if p.name not in c.transit:
        return None, share, f"access to {p.name} (transit not evaluated)"
    line = c.transit[p.name]
    if line is None:
        return False, share, f"no direct line to {p.name}"
    share = max(share, _ramp(line.total_min, ACCESS_FULL_MINUTES, ACCESS_ZERO_MINUTES))
    if p.max_transit_minutes is not None and line.total_min > p.max_transit_minutes:
        return False, share, f"direct line too slow to {p.name}"
    return True, share, ""


def _filter_location(cfg: Config, c: Candidate, n: _Notes, access_km: dict) -> None:
    if cfg.excluded_neighborhoods:
        if c.neighborhood is None:
            n.confirm("neighborhood")
        elif name_key(c.neighborhood) in {name_key(x) for x in cfg.excluded_neighborhoods}:
            n.fail("excluded neighborhood")
    _filter_listed(cfg, c, n)
    for p in cfg.places:
        if not p.required:
            continue
        reached, _, note = _reach(c, p, access_km[p.name])
        if reached is False:
            n.fail(note)
        elif reached is None:
            n.confirm(note)


def _filter_flood(cfg: Config, c: Candidate, n: _Notes) -> None:
    if not cfg.flood_enabled:
        return
    for layer, wanted in cfg.flood_maps.items():
        if not wanted.required:
            continue
        if c.flood_m is None or layer not in c.flood_m:
            n.confirm("flood distance")
        elif _flooded(c.flood_m[layer], wanted):
            n.fail(f"near flood area ({layer})")


def _flooded(dist: float | None, wanted: FloodMap) -> bool:
    """Inside the area of the map, or closer to it than the search accepts."""
    return dist is not None and (dist <= 0 or dist < wanted.min_distance_m)


def _flood_share(cfg: Config, c: Candidate) -> float | None:
    """Share of the flood points: the one of the map the property is worst in. None
    when a chosen map was not measured."""
    shares = []
    for layer, wanted in cfg.flood_maps.items():
        if c.flood_m is None or layer not in c.flood_m:
            return None
        dist = c.flood_m[layer]
        if _flooded(dist, wanted):
            shares.append(0.0)
        elif dist is None:  # farther than the distances measured
            shares.append(1.0)
        else:
            least = wanted.min_distance_m
            shares.append(1.0 - _ramp(dist, least, FLOOD_FULL_FACTOR * least))
    return min(shares, default=0.0)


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
    if key == "budget" and not rent_mode:
        ceiling = _price_ceiling(c, cfg)
        if c.sale_price is None:
            n.confirm("price")
            return 0.0
        return _ramp(c.sale_price, BUDGET_FULL_SHARE * ceiling, ceiling) if ceiling else 0.0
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
    if key == "flood":
        share = _flood_share(cfg, c)
        if share is None:
            n.confirm("flood distance")
        return share or 0.0
    if key == "access":
        scored = [p for p in cfg.places if p.has_limit]
        if not scored:
            # No place to measure: the same points for every property (a
            # property of the configuration, not of the listing).
            return 1.0
        shares = []
        for p in scored:
            reached, share, note = _reach(c, p, access_km[p.name])
            if reached is None:
                n.confirm(note)
            shares.append(share)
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
        _filter_price(cfg, c, n)
    _filter_discount(cfg, c, n)
    _filter_condo(cfg, c, n)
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

    unit = _price_per_m2(c, cfg)
    discount = _discount_pct(c, cfg)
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
        transit=dict(c.transit),
        price_per_m2=None if unit is None else round(unit, 2),
        reference_per_m2=c.price_per_m2_reference,
        discount=None if discount is None else round(discount, 2),
    )
