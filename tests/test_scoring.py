from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

import pytest

from househunter.config import Config, FloodMap, Tier, load_config
from househunter.scoring import Candidate, evaluate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "example.yaml"
PLACE = "City center (example)"
CENTER = (-30.0277, -51.2276)
KM_PER_DEGREE = math.radians(1) * 6371.0088
BUY_WEIGHTS = {
    "discount": 40,
    "neighborhood": 20,
    "condo_fee": 15,
    "parking": 10,
    "condition": 8,
    "elevator_or_low_floor": 7,
}


def rent_cfg() -> Config:
    return load_config(EXAMPLE)


def buy_cfg() -> Config:
    cfg = rent_cfg()
    filters = replace(
        cfg.filters,
        max_monthly_total=None,
        max_price=400000.0,
        max_price_with_parking=450000.0,
        max_condo_fee=600.0,
    )
    return replace(cfg, mode="buy", filters=filters, weights=dict(BUY_WEIGHTS))


def make(mode: str = "rent", **overrides) -> Candidate:
    """A rent candidate that passes every filter with every value stated."""
    values = dict(
        key="A1",
        mode=mode,
        rent=1800.0,
        sale_price=None,
        condo_fee=300.0,
        property_tax=50.0,
        other_fees=0.0,
        area_m2=60.0,
        bedrooms=2,
        bedrooms_stated=2,
        bedroom_doubts=(),
        bathrooms=1,
        parking_spaces=1,
        property_type="apartment",
        neighborhood="Moinhos de Vento",
        lat=CENTER[0],
        lon=CENTER[1],
        flood_m={"observed_2024": 1000.0, "simulation_5_3m": 500.0},
        elevator=True,
        floor=None,
        renovated=None,
        price_per_m2_reference=30.0,
        text="read",
    )
    values.update(overrides)
    return Candidate(**values)


def unknown(mode: str = "rent") -> Candidate:
    """Every value unknown: nothing stated, so nothing may fail."""
    return Candidate(
        key="A0",
        mode=mode,
        rent=None,
        sale_price=None,
        condo_fee=None,
        property_tax=None,
        other_fees=None,
        area_m2=None,
        bedrooms=None,
        bedrooms_stated=None,
        bedroom_doubts=(),
        bathrooms=None,
        parking_spaces=None,
        property_type=None,
        neighborhood=None,
        lat=None,
        lon=None,
        flood_m=None,
        elevator=None,
        floor=None,
        renovated=None,
        price_per_m2_reference=None,
        text="not read",
    )


def at_km(km: float) -> tuple[float, float]:
    """Coordinates km kilometres north of the example place (same meridian)."""
    return CENTER[0] + km / KM_PER_DEGREE, CENTER[1]


# --- rent filters -----------------------------------------------------------


def test_default_candidate_passes_without_confirmations():
    result = evaluate(make(), rent_cfg())
    assert result.passes
    assert result.failures == ()
    assert result.to_confirm == ()
    assert result.tier == "P1"
    assert result.monthly_total == pytest.approx(2150.0)
    assert result.total_complete


def test_known_parts_above_budget_fail_even_with_unknown_fees():
    result = evaluate(make(rent=2400.0, property_tax=None, other_fees=None), rent_cfg())
    assert not result.passes
    assert "monthly total above budget" in result.failures
    assert result.monthly_total == pytest.approx(2700.0)
    assert not result.total_complete


def test_unknown_fee_within_budget_is_to_confirm_not_failure():
    result = evaluate(make(property_tax=None), rent_cfg())
    assert result.passes
    assert "monthly total (fees not informed)" in result.to_confirm
    assert not result.total_complete


def test_unknown_rent_is_to_confirm():
    result = evaluate(make(rent=None), rent_cfg())
    assert result.passes
    assert "rent" in result.to_confirm
    assert result.monthly_total is None


def test_bedrooms_stated_fewer_than_minimum_fails():
    result = evaluate(make(bedrooms=1, bedrooms_stated=None), rent_cfg())
    assert "too few bedrooms" in result.failures
    result = evaluate(make(bedrooms=2, bedrooms_stated=1), rent_cfg())
    assert "text states fewer bedrooms" in result.failures
    assert not result.passes


def test_bedrooms_unknown_is_to_confirm():
    result = evaluate(make(bedrooms=None, bedrooms_stated=None), rent_cfg())
    assert result.passes
    assert "bedrooms" in result.to_confirm


def test_bedroom_text_that_does_not_confirm_is_to_confirm_only():
    doubt = evaluate(make(bedroom_doubts=("sala vira quarto",)), rent_cfg())
    assert doubt.passes
    assert "bedrooms (text does not confirm)" in doubt.to_confirm
    missing_text = evaluate(make(bedrooms_stated=None), rent_cfg())
    assert missing_text.passes
    assert "bedrooms (text does not confirm)" in missing_text.to_confirm
    differs = evaluate(make(bedrooms=3, bedrooms_stated=2), rent_cfg())
    assert differs.passes
    assert "bedrooms (text does not confirm)" in differs.to_confirm


@pytest.mark.parametrize("text", ["not read", "empty"])
def test_missing_text_is_one_note(text):
    cfg = rent_cfg()
    unread = evaluate(make(bedrooms_stated=None, elevator=None, text=text), cfg)
    assert unread.passes
    assert unread.to_confirm == (f"listing text ({text})",)
    assert unread.components["elevator_or_low_floor"] == 0.0  # unknown earns nothing
    read = evaluate(make(bedrooms_stated=None, elevator=None), cfg)
    assert "listing text (not read)" not in read.to_confirm
    assert "elevator or floor" in read.to_confirm
    assert "bedrooms (text does not confirm)" in read.to_confirm
    # A stated fact still counts, and a failure still fails, without the text.
    assert evaluate(make(text=text), cfg).components["elevator_or_low_floor"] == 5.0
    assert "too few bedrooms" in evaluate(make(bedrooms=1, text=text), cfg).failures
    # Renovation comes only from the text.
    bcfg = buy_cfg()
    unrenovated = evaluate(buy(renovated=None, text=text), bcfg)
    assert unrenovated.components["condition"] == 0.0
    assert "condition" not in unrenovated.to_confirm
    assert f"listing text ({text})" in unrenovated.to_confirm


def test_bathrooms_fail_and_unknown():
    assert "too few bathrooms" in evaluate(make(bathrooms=0), rent_cfg()).failures
    unknown_baths = evaluate(make(bathrooms=None), rent_cfg())
    assert unknown_baths.passes
    assert "bathrooms" in unknown_baths.to_confirm


def test_area_minimum_by_bedrooms_and_unknown_area():
    cfg = rent_cfg()
    cfg = replace(cfg, filters=replace(cfg.filters, min_area_m2_by_bedrooms={2: 55.0}))
    assert "area below minimum" in evaluate(make(area_m2=50.0), cfg).failures
    assert evaluate(make(area_m2=56.0), cfg).passes
    # bedrooms without an override fall back to min_area_m2 (45 in the example)
    assert evaluate(make(bedrooms=3, bedrooms_stated=3, area_m2=50.0), cfg).passes
    unknown_area = evaluate(make(area_m2=None), cfg)
    assert unknown_area.passes
    assert "area" in unknown_area.to_confirm


def test_property_type_fails_when_stated_and_confirms_when_unknown():
    assert "property type" in evaluate(make(property_type="house"), rent_cfg()).failures
    result = evaluate(make(property_type=None), rent_cfg())
    assert result.passes
    assert "property type" in result.to_confirm


def test_require_parking_fails_on_zero_and_confirms_unknown():
    cfg = rent_cfg()
    cfg = replace(cfg, filters=replace(cfg.filters, require_parking=True))
    assert "no parking" in evaluate(make(parking_spaces=0), cfg).failures
    unknown_parking = evaluate(make(parking_spaces=None), cfg)
    assert unknown_parking.passes
    assert "parking" in unknown_parking.to_confirm
    assert evaluate(make(parking_spaces=0), rent_cfg()).passes


def test_excluded_neighborhood_fails_by_name_key_and_unknown_confirms():
    cfg = replace(rent_cfg(), excluded_neighborhoods=("Arquipélago",))
    result = evaluate(make(neighborhood="ARQUIPELAGO"), cfg)
    assert "excluded neighborhood" in result.failures
    unknown_neighborhood = evaluate(make(neighborhood=None), cfg)
    assert unknown_neighborhood.passes
    assert "neighborhood" in unknown_neighborhood.to_confirm


def test_flood_distance_below_minimum_fails_per_layer():
    result = evaluate(make(flood_m={"observed_2024": 200.0, "simulation_5_3m": 500.0}), rent_cfg())
    assert result.failures == ("near flood area (observed_2024)",)
    assert not result.passes


def test_flood_none_inside_dict_passes_and_unknown_confirms():
    beyond = evaluate(make(flood_m={"observed_2024": None, "simulation_5_3m": None}), rent_cfg())
    assert beyond.passes
    assert beyond.to_confirm == ()
    unknown = evaluate(make(flood_m=None), rent_cfg())
    assert unknown.passes
    assert "flood distance" in unknown.to_confirm
    missing_layer = evaluate(make(flood_m={"observed_2024": 900.0}), rent_cfg())
    assert missing_layer.passes
    assert "flood distance" in missing_layer.to_confirm


@pytest.mark.parametrize("mode", ["rent", "buy"])
def test_flood_maps_work_the_same_in_both_types_of_search(mode):
    base = rent_cfg() if mode == "rent" else buy_cfg()
    cfg = replace(
        base,
        flood_maps={"a": FloodMap(100), "b": FloodMap(200, required=False), "c": FloodMap(0)},
        weights={"flood": 100},
    )

    def result(**meters):
        return evaluate(make(mode, sale_price=300000.0, flood_m=meters), cfg)

    def failures(**meters):
        return [f for f in result(**meters).failures if "flood" in f]

    assert result(a=300, b=600, c=1).score == 100  # three times each distance; just outside c
    assert result(a=200, b=600, c=1).score == 50  # the worst map gives the points
    assert result(a=None, b=None, c=None).score == 100  # beyond the measured range
    assert failures(a=99, b=600, c=1) == ["near flood area (a)"]
    assert failures(a=100, b=600, c=0) == ["near flood area (c)"]  # inside the area
    optional = result(a=300, b=50, c=1)
    assert failures(a=300, b=50, c=1) == [] and optional.score == 0
    unknown = result(a=300, c=1)  # b was not measured: no points, nothing fails
    assert unknown.score == 0 and "flood distance" in unknown.to_confirm


def test_an_optional_map_not_measured_asks_nothing_without_points():
    cfg = replace(rent_cfg(), flood_maps={"b": FloodMap(200, required=False)})
    assert "flood distance" not in evaluate(make(flood_m=None), cfg).to_confirm


def test_criteria_of_one_type_of_search_work_in_the_other():
    weights = {"budget": 40, "price_per_m2": 30, "extra_bathroom": 30}
    buy = replace(buy_cfg(), weights=weights)
    home = dict(sale_price=300000.0, area_m2=60.0, price_per_m2_reference=6250.0, bathrooms=2)
    result = evaluate(make("buy", **home), buy)  # 300,000 of up to 450,000 with parking
    assert result.components == {"budget": 40.0, "price_per_m2": 30.0, "extra_bathroom": 30.0}
    missing = evaluate(make("buy", **{**home, "sale_price": None}), buy)
    assert missing.components["budget"] == 0 and "price" in missing.to_confirm

    base = rent_cfg()
    filters = replace(base.filters, max_condo_fee=200.0, min_discount_pct=10.0)
    weights = {"discount": 40, "condo_fee": 30, "condition": 30}
    rent = replace(base, filters=filters, weights=weights)
    cheap = evaluate(make(rent=1440.0, condo_fee=100.0, renovated=True), rent)  # 24 of 30 R$/m²
    assert cheap.passes and cheap.score == 100
    dear = evaluate(make(rent=1800.0, condo_fee=300.0), rent)
    assert set(dear.failures) == {"discount below minimum", "condo fee above limit"}


def test_flood_check_is_skipped_when_disabled():
    cfg = replace(rent_cfg(), flood_enabled=False)
    result = evaluate(make(flood_m=None, bedrooms=2), cfg)
    assert result.passes
    assert "flood distance" not in result.to_confirm


def test_required_place_beyond_limit_is_to_confirm_not_failure():
    point = at_km(6.0)
    result = evaluate(make(lat=point[0], lon=point[1]), rent_cfg())
    assert result.passes
    assert f"access to {PLACE} (transit not evaluated)" in result.to_confirm
    assert result.access_km[PLACE] == pytest.approx(6.0, rel=1e-3)


def test_required_place_unknown_coordinates_is_to_confirm():
    result = evaluate(make(lat=None, lon=None), rent_cfg())
    assert result.passes
    assert f"access to {PLACE}" in result.to_confirm
    assert result.access_km[PLACE] is None


# --- buy filters ------------------------------------------------------------


def buy(**overrides) -> Candidate:
    values = dict(
        rent=None,
        sale_price=380000.0,
        condo_fee=300.0,
        property_tax=None,
        other_fees=None,
        price_per_m2_reference=8000.0,
        renovated=True,
    )
    values.update(overrides)
    return make("buy", **values)


def test_buy_default_candidate_passes_with_score_100():
    result = evaluate(buy(), buy_cfg())
    assert result.passes
    assert result.to_confirm == ()
    assert result.score == pytest.approx(100.0)
    assert result.monthly_total is None
    assert not result.total_complete


def test_buy_price_ceiling_depends_on_parking():
    cfg = buy_cfg()
    assert (
        "price above budget" in evaluate(buy(sale_price=420000.0, parking_spaces=0), cfg).failures
    )
    assert evaluate(buy(sale_price=420000.0, parking_spaces=1), cfg).passes
    assert (
        "price above budget" in evaluate(buy(sale_price=460000.0, parking_spaces=1), cfg).failures
    )


def test_buy_unknown_price_is_to_confirm():
    result = evaluate(buy(sale_price=None), buy_cfg())
    assert result.passes
    assert "price" in result.to_confirm


def test_buy_condo_fee_limit_fails_and_unknown_confirms():
    cfg = buy_cfg()
    assert "condo fee above limit" in evaluate(buy(condo_fee=650.0), cfg).failures
    unknown = evaluate(buy(condo_fee=None), cfg)
    assert unknown.passes
    assert "condo fee" in unknown.to_confirm


# --- tiers --------------------------------------------------------------------


def test_tier_by_neighborhood_name_key_and_fallback_tier():
    assert evaluate(make(neighborhood="moinhos de  vento"), rent_cfg()).tier == "P1"
    far = at_km(50.0)
    result = evaluate(make(neighborhood="Santana", lat=far[0], lon=far[1]), rent_cfg())
    assert result.tier == "P3"


def test_tier_near_place_uses_straight_distance():
    near = at_km(2.0)
    result = evaluate(make(neighborhood="Santana", lat=near[0], lon=near[1]), rent_cfg())
    assert result.tier == "P2"


def test_tier_unknown_without_catch_all_is_none():
    cfg = rent_cfg()
    tiers = (
        Tier("P1", neighborhoods=("Moinhos de Vento",)),
        Tier("P2", near_place=PLACE, max_km=3.0),
    )
    cfg = replace(cfg, tiers=tiers)
    result = evaluate(unknown(), cfg)
    assert result.tier is None
    assert "neighborhood tier" in result.to_confirm
    assert result.components["neighborhood"] == 0.0


def test_tier_matched_after_unknown_tier_earns_no_points_but_is_flagged():
    point = at_km(1.0)
    result = evaluate(make(neighborhood=None, lat=point[0], lon=point[1]), rent_cfg())
    # P1 could not be checked, so P2 is not a fact: the tier stays unknown.
    assert result.tier is None
    assert "neighborhood tier" in result.to_confirm
    assert result.components["neighborhood"] == 0.0


# --- score components -------------------------------------------------------


def test_budget_full_linear_and_zero_points():
    cfg = rent_cfg()
    full = evaluate(make(rent=1875.0, condo_fee=0.0, property_tax=0.0), cfg)
    assert full.components["budget"] == pytest.approx(25.0)
    mid = evaluate(make(rent=2187.5, condo_fee=0.0, property_tax=0.0), cfg)
    assert mid.components["budget"] == pytest.approx(12.5)
    zero = evaluate(make(rent=2500.0, condo_fee=0.0, property_tax=0.0), cfg)
    assert zero.components["budget"] == pytest.approx(0.0)


def test_budget_gets_no_points_until_total_is_complete():
    result = evaluate(make(property_tax=None), rent_cfg())
    assert result.components["budget"] == 0.0


def test_access_points_at_limit_midpoint_and_triple_distance():
    cfg = rent_cfg()
    for km, expected in ((2.0, 20.0), (4.0, 10.0), (6.0, 0.0), (9.0, 0.0)):
        point = at_km(km)
        result = evaluate(make(lat=point[0], lon=point[1]), cfg)
        assert result.components["access"] == pytest.approx(expected, abs=0.01), km


def test_access_unknown_coordinates_earn_zero_and_confirm():
    result = evaluate(make(lat=None, lon=None), rent_cfg())
    assert result.components["access"] == 0.0
    assert f"access to {PLACE}" in result.to_confirm


def test_access_without_limited_places_is_full():
    cfg = rent_cfg()
    cfg = replace(
        cfg, places=(replace(cfg.places[0], max_straight_km=None, max_walk_to_stop_m=None),)
    )
    point = at_km(30.0)
    result = evaluate(make(lat=point[0], lon=point[1]), cfg)
    assert result.components["access"] == pytest.approx(20.0)


def test_price_per_m2_rent_boundaries():
    cfg = rent_cfg()
    # rent 1000 over 100 m2 = 10 per m2
    base = dict(rent=1000.0, condo_fee=0.0, property_tax=0.0, area_m2=100.0)
    at_80 = evaluate(make(price_per_m2_reference=12.5, **base), cfg)
    assert at_80.components["price_per_m2"] == pytest.approx(15.0)
    at_100 = evaluate(make(price_per_m2_reference=10.0, **base), cfg)
    assert at_100.components["price_per_m2"] == pytest.approx(7.5)
    at_120 = evaluate(make(price_per_m2_reference=10 / 1.2, **base), cfg)
    assert at_120.components["price_per_m2"] == pytest.approx(0.0, abs=1e-9)


def test_price_per_m2_unknown_reference_confirms():
    result = evaluate(make(price_per_m2_reference=None), rent_cfg())
    assert result.components["price_per_m2"] == 0.0
    assert "price per m2" in result.to_confirm


def test_parking_extra_bathroom_and_elevator_components():
    cfg = rent_cfg()
    assert evaluate(make(parking_spaces=1), cfg).components["parking"] == 5.0
    assert evaluate(make(parking_spaces=0), cfg).components["parking"] == 0.0
    unknown_parking = evaluate(make(parking_spaces=None), cfg)
    assert unknown_parking.components["parking"] == 0.0
    assert "parking" in unknown_parking.to_confirm

    assert evaluate(make(bathrooms=2), cfg).components["extra_bathroom"] == 5.0
    assert evaluate(make(bathrooms=1), cfg).components["extra_bathroom"] == 0.0

    assert evaluate(make(elevator=True, floor=9), cfg).components["elevator_or_low_floor"] == 5.0
    assert evaluate(make(elevator=False, floor=1), cfg).components["elevator_or_low_floor"] == 5.0
    high = evaluate(make(elevator=False, floor=5), cfg)
    assert high.components["elevator_or_low_floor"] == 0.0
    assert "elevator or floor" not in high.to_confirm
    unknown = evaluate(make(elevator=None, floor=None), cfg)
    assert unknown.components["elevator_or_low_floor"] == 0.0
    assert "elevator or floor" in unknown.to_confirm


def test_buy_discount_boundaries():
    cfg = buy_cfg()
    # reference 8000 per m2: 80% = 6400, 100% = 8000
    at_80 = evaluate(buy(sale_price=6400.0 * 60, area_m2=60.0), cfg)
    assert at_80.components["discount"] == pytest.approx(40.0)
    at_100 = evaluate(buy(sale_price=8000.0 * 60, area_m2=60.0), cfg)
    assert at_100.components["discount"] == pytest.approx(0.0)
    mid = evaluate(buy(sale_price=7200.0 * 60, area_m2=60.0), cfg)
    assert mid.components["discount"] == pytest.approx(20.0)


def test_buy_condo_fee_boundaries_with_and_without_limit():
    cfg = buy_cfg()
    assert evaluate(buy(condo_fee=300.0), cfg).components["condo_fee"] == pytest.approx(15.0)
    assert evaluate(buy(condo_fee=450.0), cfg).components["condo_fee"] == pytest.approx(7.5)
    assert evaluate(buy(condo_fee=600.0), cfg).components["condo_fee"] == pytest.approx(0.0)
    # Without a limit there is no scale (the configuration requires one).
    no_limit = replace(cfg, filters=replace(cfg.filters, max_condo_fee=None))
    assert evaluate(buy(condo_fee=500.0), no_limit).components["condo_fee"] == 0.0


def test_buy_condition_only_renovated_earns_points():
    cfg = buy_cfg()
    assert evaluate(buy(renovated=True), cfg).components["condition"] == 8.0
    not_renovated = evaluate(buy(renovated=False), cfg)
    assert not_renovated.components["condition"] == 0.0
    unknown = evaluate(buy(renovated=None), cfg)
    assert unknown.components["condition"] == 0.0 and "condition" in unknown.to_confirm


# --- score totals -----------------------------------------------------------


def test_ideal_rent_candidate_scores_100():
    point = CENTER
    ideal = make(
        rent=1500.0,
        condo_fee=0.0,
        property_tax=0.0,
        other_fees=0.0,
        area_m2=75.0,
        bathrooms=2,
        lat=point[0],
        lon=point[1],
        price_per_m2_reference=30.0,
    )
    result = evaluate(ideal, rent_cfg())
    assert result.score == pytest.approx(100.0)
    assert result.components == {
        "budget": 25.0,
        "neighborhood": 25.0,
        "access": 20.0,
        "price_per_m2": 15.0,
        "parking": 5.0,
        "extra_bathroom": 5.0,
        "elevator_or_low_floor": 5.0,
    }
    assert result.to_confirm == ()


def test_ideal_buy_candidate_scores_100():
    assert evaluate(buy(), buy_cfg()).score == pytest.approx(100.0)


def test_components_have_exactly_the_configured_criteria():
    result = evaluate(make(), rent_cfg())
    assert set(result.components) == set(rent_cfg().weights)
    result = evaluate(buy(), buy_cfg())
    assert set(result.components) == set(BUY_WEIGHTS)


def test_all_unknown_candidate_passes_with_score_zero_and_many_confirmations():
    result = evaluate(unknown(), rent_cfg())
    assert result.passes
    assert result.failures == ()
    assert result.score == 0.0
    assert all(points == 0.0 for points in result.components.values())
    assert len(result.to_confirm) >= 10
    assert len(set(result.to_confirm)) == len(result.to_confirm)
    assert result.monthly_total is None
    assert not result.total_complete


def test_all_unknown_buy_candidate_passes_with_score_zero():
    result = evaluate(unknown("buy"), buy_cfg())
    assert result.passes
    assert result.score == 0.0
    assert "price" in result.to_confirm
    assert "condo fee" in result.to_confirm


# -- regressions from the stage 6 review ---------------------------------------------


def test_buy_price_between_ceilings_with_parking_unknown_is_to_confirm():
    from househunter.scoring import evaluate

    c = _buy_candidate_for_review(sale_price=420000, parking_spaces=None)
    result = evaluate(c, _buy_config_for_review())
    assert result.passes and "price (parking not informed)" in result.to_confirm
    over = evaluate(
        _buy_candidate_for_review(sale_price=460000, parking_spaces=None), _buy_config_for_review()
    )
    assert "price above budget" in over.failures
    without = evaluate(
        _buy_candidate_for_review(sale_price=420000, parking_spaces=0), _buy_config_for_review()
    )
    assert "price above budget" in without.failures


def test_unknown_tier_is_not_shown_as_the_catch_all():
    from dataclasses import replace

    from househunter.scoring import evaluate

    c = _buy_candidate_for_review(sale_price=300000)
    c = replace(c, mode="rent", rent=1000, neighborhood=None, lat=None, lon=None)
    rent_cfg = _rent_config_for_review()
    result = evaluate(c, rent_cfg)
    assert result.tier is None and "neighborhood tier" in result.to_confirm


def test_required_place_that_accepts_a_line_is_to_confirm_until_it_is_looked_up():
    from dataclasses import replace

    from househunter.config import Place
    from househunter.scoring import evaluate

    cfg = replace(
        _rent_config_for_review(),
        places=(Place("Lugar Exemplo", -30.03, -51.22, max_walk_to_stop_m=750),),
    )
    c = replace(_buy_candidate_for_review(sale_price=1), mode="rent", rent=1000)
    result = evaluate(c, cfg)
    assert "access to Lugar Exemplo (transit not evaluated)" in result.to_confirm


def _rent_config_for_review():
    from pathlib import Path

    from househunter.config import load_config

    return load_config(Path(__file__).resolve().parents[1] / "config" / "example.yaml")


def _buy_config_for_review():
    from dataclasses import replace

    cfg = _rent_config_for_review()
    return replace(
        cfg,
        mode="buy",
        filters=replace(
            cfg.filters,
            max_monthly_total=None,
            max_price=400000,
            max_price_with_parking=450000,
            max_condo_fee=600,
        ),
        weights={
            "discount": 40,
            "neighborhood": 20,
            "condo_fee": 15,
            "parking": 10,
            "condition": 8,
            "elevator_or_low_floor": 7,
        },
    )


def _buy_candidate_for_review(**kw):
    from househunter.scoring import Candidate

    base = dict(
        key="guarida:1",
        mode="buy",
        rent=None,
        sale_price=380000,
        condo_fee=300,
        property_tax=50,
        other_fees=0,
        area_m2=60,
        bedrooms=2,
        bedrooms_stated=2,
        bedroom_doubts=(),
        bathrooms=1,
        parking_spaces=1,
        property_type="apartment",
        neighborhood="Cidade Baixa",
        lat=-30.04,
        lon=-51.22,
        flood_m={"observed_2024": 1000.0, "simulation_5_3m": 1000.0},
        elevator=True,
        floor=3,
        renovated=None,
        price_per_m2_reference=7000.0,
        text="read",
    )
    base.update(kw)
    return Candidate(**base)
