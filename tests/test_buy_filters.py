"""Stage 6, buy criteria: discount, condo fee exception, only_listed, result fields.

Hand-computed numbers. Reference 8000 R$/m² and 60 m² unless stated, so a sale
price P gives a discount of 100 * (1 - (P / 60) / 8000):
  P = 408000 -> 15.0 %   P = 408600 -> 14.875 %   P = 432000 -> 10.0 %
  P = 432600 -> 9.875 %  P = 336000 -> 30.0 %   P = 336480 -> 29.9 %
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_scoring import BUY_WEIGHTS, PLACE, at_km, buy, make

from househunter.config import Tier, load_config
from househunter.scoring import evaluate

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def cfg(*, listed: bool = False, tiers=None, **filters):
    base = load_config(ROOT / "config" / "example.yaml")
    values = dict(
        max_monthly_total=None,
        max_price=500000.0,
        max_price_with_parking=550000.0,
        max_condo_fee=800.0,
    )
    values.update(filters)
    f = replace(base.filters, **values)
    out = replace(base, mode="buy", filters=f, weights=dict(BUY_WEIGHTS))
    if tiers is not None:
        out = replace(out, tiers=tiers, only_listed_neighborhoods=listed)
    return out


DISCOUNT = dict(min_discount_pct=15.0, min_discount_pct_with_parking=10.0)
EXCEPTION = dict(max_condo_fee_exception=950.0, condo_fee_exception_discount_pct=30.0)


# --- discount -----------------------------------------------------------------


def test_discount_exactly_at_the_minimum_passes_without_parking():
    c = cfg(**DISCOUNT)
    r = evaluate(buy(sale_price=408000.0, parking_spaces=0), c)
    assert r.passes and "discount below minimum" not in r.failures
    assert r.discount == pytest.approx(15.0)


def test_discount_just_below_the_minimum_fails_without_parking():
    r = evaluate(buy(sale_price=408600.0, parking_spaces=0), cfg(**DISCOUNT))
    assert not r.passes
    assert r.failures == ("discount below minimum",)
    assert r.discount == pytest.approx(14.875, abs=0.01)  # stored rounded to 2 decimals


def test_with_parking_the_lower_minimum_applies():
    c = cfg(**DISCOUNT)
    assert evaluate(buy(sale_price=408600.0, parking_spaces=1), c).passes  # 14.875 >= 10
    assert evaluate(buy(sale_price=432000.0, parking_spaces=1), c).passes  # exactly 10.0
    r = evaluate(buy(sale_price=432600.0, parking_spaces=1), c)  # 9.875 < 10
    assert r.failures == ("discount below minimum",)


def test_with_parking_zero_spaces_the_higher_minimum_applies():
    r = evaluate(buy(sale_price=432000.0, parking_spaces=0), cfg(max_price=500000.0, **DISCOUNT))
    assert r.failures == ("discount below minimum",)


def test_parking_unknown_between_the_two_minimums_is_to_confirm():
    r = evaluate(buy(sale_price=408600.0, parking_spaces=None), cfg(**DISCOUNT))
    assert r.passes
    assert "discount (parking not informed)" in r.to_confirm
    assert r.failures == ()


def test_parking_unknown_below_both_minimums_fails():
    r = evaluate(buy(sale_price=432600.0, parking_spaces=None), cfg(**DISCOUNT))
    assert r.failures == ("discount below minimum",)


def test_discount_unknown_is_to_confirm_price_per_m2():
    r = evaluate(buy(price_per_m2_reference=None), cfg(**DISCOUNT))
    assert r.passes
    assert "price per m2" in r.to_confirm
    assert r.discount is None and r.reference_per_m2 is None


def test_discount_without_minimum_is_not_a_filter():
    r = evaluate(buy(sale_price=440000.0, parking_spaces=0), cfg())  # 8.33 %, no minimum
    assert r.passes and "discount below minimum" not in r.failures


# --- condo fee exception --------------------------------------------------------


def test_condo_fee_at_the_limit_and_at_the_exception_with_parking_passes():
    c = cfg(**EXCEPTION)
    assert evaluate(buy(condo_fee=800.0), c).passes
    assert evaluate(buy(condo_fee=801.0, parking_spaces=1), c).passes
    assert evaluate(buy(condo_fee=950.0, parking_spaces=1), c).passes  # exactly the exception


def test_condo_fee_above_the_exception_fails():
    r = evaluate(buy(condo_fee=951.0, parking_spaces=1), cfg(**EXCEPTION))
    assert r.failures == ("condo fee above limit",)


def test_condo_fee_in_exception_without_parking_needs_the_discount():
    c = cfg(**EXCEPTION)
    # 336000 is a 30.0 % discount: exactly the exception discount passes.
    assert evaluate(buy(sale_price=336000.0, condo_fee=900.0, parking_spaces=0), c).passes
    # 336480 is 29.9 %: no parking, not enough discount.
    r = evaluate(buy(sale_price=336480.0, condo_fee=900.0, parking_spaces=0), c)
    assert r.failures == ("condo fee above limit",)


def test_condo_exception_undecided_is_to_confirm():
    c = cfg(**EXCEPTION)
    # Parking unknown and the discount (29.9 %) is not enough: parking could decide.
    r = evaluate(buy(sale_price=336480.0, condo_fee=900.0, parking_spaces=None), c)
    assert r.passes
    assert "condo fee (exception not confirmed)" in r.to_confirm
    # No parking and the discount unknown: the discount could decide.
    r = evaluate(buy(condo_fee=900.0, parking_spaces=0, price_per_m2_reference=None), c)
    assert r.passes
    assert "condo fee (exception not confirmed)" in r.to_confirm


def test_condo_exception_discount_accepts_when_parking_is_unknown():
    r = evaluate(buy(sale_price=336000.0, condo_fee=900.0, parking_spaces=None), cfg(**EXCEPTION))
    assert r.passes and "condo fee (exception not confirmed)" not in r.to_confirm


def test_condo_fee_above_the_limit_without_exception_fails_as_before():
    r = evaluate(buy(condo_fee=900.0, parking_spaces=1), cfg())
    assert r.failures == ("condo fee above limit",)


# --- only_listed --------------------------------------------------------------

LISTED_TIERS = (
    Tier("P1", ("Moinhos de Vento",)),
    Tier("P2", near_place=PLACE, max_km=3.0),
)


def test_only_listed_fails_a_known_neighborhood_no_tier_names():
    c = cfg(listed=True, tiers=LISTED_TIERS)
    lat, lon = at_km(10.0)
    r = evaluate(buy(neighborhood="Bairro Exemplo", lat=lat, lon=lon), c)
    assert r.failures == ("neighborhood not listed",)


def test_only_listed_passes_a_named_neighborhood_whatever_the_spelling():
    c = cfg(listed=True, tiers=LISTED_TIERS)
    lat, lon = at_km(10.0)
    assert evaluate(buy(neighborhood="MOINHOS DE VENTO", lat=lat, lon=lon), c).passes


def test_only_listed_near_place_lists_a_listing_outside_the_names():
    c = cfg(listed=True, tiers=LISTED_TIERS)
    r = evaluate(buy(neighborhood="Bairro Exemplo"), c)  # default point: at the place
    assert r.passes and r.failures == ()


def test_only_listed_unknown_neighborhood_is_to_confirm_not_failure():
    c = cfg(listed=True, tiers=LISTED_TIERS)
    lat, lon = at_km(10.0)
    r = evaluate(buy(neighborhood=None, lat=lat, lon=lon), c)
    assert r.passes and "neighborhood" in r.to_confirm


def test_only_listed_off_lets_any_neighborhood_pass():
    c = cfg(listed=False, tiers=LISTED_TIERS)
    lat, lon = at_km(10.0)
    assert evaluate(buy(neighborhood="Bairro Exemplo", lat=lat, lon=lon), c).passes


# --- result fields ----------------------------------------------------------------


def test_result_carries_price_reference_and_discount_for_buy():
    r = evaluate(buy(sale_price=408000.0, parking_spaces=0), cfg(**DISCOUNT))
    assert r.price_per_m2 == pytest.approx(6800.0)
    assert r.reference_per_m2 == pytest.approx(8000.0)
    assert r.discount == pytest.approx(15.0)


def test_result_for_rent_uses_the_rent_per_m2():
    rent = load_config(ROOT / "config" / "example.yaml")
    r = evaluate(make("rent", rent=1800.0, area_m2=60.0, price_per_m2_reference=36.0), rent)
    assert r.price_per_m2 == pytest.approx(30.0)
    assert r.discount == pytest.approx(100 * (1 - 30 / 36), abs=0.01)


def test_result_fields_are_none_when_unknown():
    r = evaluate(buy(sale_price=None, area_m2=None), cfg(**DISCOUNT))
    assert r.price_per_m2 is None and r.discount is None


# --- minimum area by bedrooms with unknown bedrooms -------------------------------


@pytest.mark.parametrize(
    ("area", "bedrooms", "passes", "note"),
    [
        (40.0, None, True, True),  # enough for 1 bedroom, not for 2: the count decides
        (40.0, 1, True, False),
        (40.0, 2, False, False),
        (30.0, None, False, False),  # below every minimum
        (60.0, None, True, False),  # above every minimum
        (0.0, 2, True, False),  # a printed 0 is not an area
    ],
)
def test_minimum_area_when_it_depends_on_the_bedrooms(area, bedrooms, passes, note):
    c = cfg(min_bedrooms=1, min_area_m2=50.0, min_area_m2_by_bedrooms={1: 35.0})
    r = evaluate(buy(area_m2=area, bedrooms=bedrooms, bedrooms_stated=None), c)
    assert ("area below minimum" not in r.failures) is passes
    assert ("area (bedrooms not informed)" in r.to_confirm) is note
    assert ("area" in r.to_confirm) is (area == 0)


def test_minimum_area_only_by_bedrooms_is_to_confirm_when_they_are_unknown():
    c = cfg(min_bedrooms=1, min_area_m2=None, min_area_m2_by_bedrooms={1: 35.0, 2: 50.0})
    r = evaluate(buy(area_m2=40.0, bedrooms=None, bedrooms_stated=None), c)
    assert r.passes and "area (bedrooms not informed)" in r.to_confirm
