from __future__ import annotations

import math

import pytest

from househunter.models import NOT_INFORMED, Listing, display


def make(**kw) -> Listing:
    base = dict(source="example", source_id="1", url="https://example.org/ad/1")
    base.update(kw)
    return Listing(**base)


def test_missing_values_stay_none_and_display_as_not_informed():
    ad = make(rent=1500)
    assert ad.condo_fee is None
    assert display(ad.condo_fee) == NOT_INFORMED
    assert display("  ") == NOT_INFORMED
    assert display(0) == "0"  # zero is a value, not a missing one
    assert display(1500.0) == "1500"


def test_key_and_round_trip():
    ad = make(rent=1500, bedrooms=2, lat=-30.03, lon=-51.22, extra={"code": "A1"})
    assert ad.key == "example:1"
    assert Listing.from_dict(ad.to_dict()) == ad


def test_from_dict_rejects_unknown_fields():
    data = make().to_dict() | {"rooms": 3}
    with pytest.raises(ValueError, match="unknown Listing fields: rooms"):
        Listing.from_dict(data)


@pytest.mark.parametrize(
    "kw, message",
    [
        (dict(source=""), "source must be non-empty"),
        (dict(source="a:b"), "must not contain ':'"),
        (dict(url="ftp://example.org"), "http\\(s\\) URL with a host"),
        (dict(url="http://"), "http\\(s\\) URL with a host"),
        (dict(extra={"when": object()}), "plain JSON values"),
        (dict(extra={"x": float("nan")}), "plain JSON values"),
        (dict(rent=-1), "finite number >= 0"),
        (dict(rent=math.nan), "finite number >= 0"),
        (dict(rent=True), "must be a number"),
        (dict(rent="1500"), "must be a number"),
        (dict(bedrooms=2.5), "whole number"),
        (dict(bedrooms=True), "whole number"),
        (dict(lat=-30.0), "given together"),
        (dict(lat=100.0, lon=0.0), "out of range"),
        (dict(title=3), "must be text"),
        (dict(extra=[]), "must be a mapping"),
    ],
)
def test_invalid_listings_are_rejected(kw, message):
    with pytest.raises(ValueError, match=message):
        make(**kw)


@pytest.mark.parametrize("data", [{}, [], {"source": "example", "source_id": "1"}])
def test_from_dict_rejects_incomplete_data_with_value_error(data):
    with pytest.raises(ValueError):
        Listing.from_dict(data)


def test_prices():
    ad = make(rent=1500, condo_fee=0)
    assert ad.prices() == {
        "rent": 1500,
        "sale_price": None,
        "condo_fee": 0,
        "property_tax": None,
        "other_fees": None,
    }
