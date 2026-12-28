import random
import time

import pytest

from househunter.dedup import (
    Item,
    distance_m,
    group,
    normalize_street,
    same_building,
    same_property,
    text_similarity,
)
from househunter.models import Listing

LAT, LON = -30.03, -51.20
TEXT = (
    "Apartamento amplo com sala para dois ambientes, cozinha planejada, banheiro social, "
    "area de servico separada, vaga coberta e andar alto com vista para a rua calma."
)
TEXT_OTHER = (
    "Sala comercial no terreo, com acesso direto pela avenida, banheiro privativo, "
    "sem vaga, ideal para escritorio pequeno em regiao movimentada do centro da cidade."
)


def make(source="alpha", sid="1", **fields) -> Listing:
    fields.setdefault("url", f"https://example.org/{source}/{sid}")
    return Listing(source=source, source_id=sid, **fields)


def item(description=None, **fields) -> Item:
    return Item(listing=make(**fields), description=description)


def test_normalize_street_expands_and_strips():
    expected = "avenida protasio alves 2196"
    assert normalize_street("Av. Protásio Alves", "2196") == expected
    assert normalize_street("Avenida Protasio Alves", "2196") == expected
    assert normalize_street("AV PROTASIO ALVES", "2.196") == expected
    assert normalize_street("Avda. Protasio Alves", "2196/301") == expected


def test_normalize_street_other_abbreviations():
    assert normalize_street("R. Exemplo", "120") == "rua exemplo 120"
    assert normalize_street("Pç Exemplo", "10") == "praca exemplo 10"
    assert normalize_street("Pca. Exemplo", "10") == "praca exemplo 10"
    assert normalize_street("Trav. Exemplo", "5") == "travessa exemplo 5"
    assert normalize_street("Est. Exemplo", "7") == "estrada exemplo 7"
    assert normalize_street("Al. Exemplo", "8") == "alameda exemplo 8"


def test_normalize_street_drops_repeated_number_in_street():
    assert normalize_street("Rua Exemplo 10", "10") == "rua exemplo 10"


def test_normalize_street_missing_values():
    assert normalize_street(None, "10") is None
    assert normalize_street("Rua Exemplo", None) is None
    assert normalize_street("", "10") is None
    assert normalize_street("Rua Exemplo", "S/N") is None
    assert normalize_street("Rua Exemplo", "  ") is None


def test_distance_m():
    assert distance_m(LAT, LON, LAT, LON) == pytest.approx(0.0, abs=1e-6)
    # 0.001 degree of latitude is about 111.2 m
    assert distance_m(LAT, LON, LAT + 0.001, LON) == pytest.approx(111.2, abs=0.5)


def test_text_similarity_none_for_short_texts():
    assert text_similarity("curto texto com poucas palavras", TEXT) is None
    assert text_similarity(None, TEXT) is None
    assert text_similarity(TEXT, TEXT) == pytest.approx(1.0)
    assert text_similarity(TEXT, TEXT_OTHER) < 0.2


def test_join_across_sites_with_small_differences():
    a = item(
        source="alpha",
        sid="1",
        street="Rua Exemplo",
        number="120",
        lat=LAT,
        lon=LON,
        area_m2=61,
        bedrooms=2,
        rent=2000,
    )
    b = item(
        source="beta",
        sid="9",
        street="R. Exemplo",
        number="120",
        lat=LAT + 0.0001,
        lon=LON,
        area_m2=62,
        bedrooms=2,
        rent=2100,
    )
    assert same_property(a, b) == "same building, area 61/62 m²"
    (only,) = group([a, b])
    assert only.keys == ("alpha:1", "beta:9")
    assert only.building == "alpha:1"
    assert only.reasons == ("same building, area 61/62 m²",)


def test_no_join_when_bedrooms_differ():
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, area_m2=61)
    a = item(source="alpha", sid="1", bedrooms=2, **fields)
    b = item(source="beta", sid="2", bedrooms=3, **fields)
    assert same_property(a, b) is None
    assert len(group([a, b])) == 2


def test_no_join_when_area_differs_by_10_m2():
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, bedrooms=2)
    a = item(source="alpha", sid="1", area_m2=61, **fields)
    b = item(source="beta", sid="2", area_m2=71, **fields)
    assert same_property(a, b) is None
    assert len(group([a, b])) == 2


def test_two_units_of_one_building_on_one_site_stay_apart():
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, bedrooms=2)
    a = item(TEXT, source="alpha", sid="1", area_m2=61, **fields)
    b = item(TEXT_OTHER, source="alpha", sid="2", area_m2=80, **fields)
    assert same_building(a.listing, b.listing) == "same address"
    first, second = group([a, b])
    assert first.keys == ("alpha:1",)
    assert second.keys == ("alpha:2",)
    assert first.building == second.building == "alpha:1"


def test_reposted_same_text_on_one_site_joins():
    fields = dict(
        street="Rua Exemplo", number="120", lat=LAT, lon=LON, area_m2=61, bedrooms=2, rent=1800
    )
    a = item(TEXT, source="alpha", sid="1", **fields)
    b = item(TEXT, source="alpha", sid="2", **fields)
    (only,) = group([a, b])
    assert only.keys == ("alpha:1", "alpha:2")
    assert only.reasons == ("same text 1.00",)


def test_text_rule_joins_when_one_side_has_no_address():
    a = item(
        TEXT,
        source="alpha",
        sid="1",
        street="Rua Exemplo",
        number="120",
        lat=LAT,
        lon=LON,
        area_m2=61,
        bedrooms=2,
    )
    b = item(TEXT, source="beta", sid="5", area_m2=61, bedrooms=2)
    assert same_property(a, b) == "same text 1.00"
    (only,) = group([a, b])
    assert only.keys == ("alpha:1", "beta:5")


def test_missing_data_never_joins():
    a = item(source="alpha", sid="1", area_m2=61, bedrooms=2, rent=2000)
    b = item(source="beta", sid="2", area_m2=61, bedrooms=2, rent=2000)
    assert same_property(a, b) is None
    assert same_building(a.listing, b.listing) is None
    assert [g.keys for g in group([a, b])] == [("alpha:1",), ("beta:2",)]


def test_transitive_groups():
    # A~B and B~C, and A and C are compatible too: one group.
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, bedrooms=2)
    a = item(source="alpha", sid="1", rent=2000, area_m2=60, **fields)
    b = item(source="beta", sid="2", rent=2100, area_m2=62, **fields)
    c = item(source="gamma", sid="3", rent=2200, area_m2=63, **fields)
    (only,) = group([a, b, c])
    assert only.keys == ("alpha:1", "beta:2", "gamma:3")


def test_a_rent_chain_does_not_join_incompatible_ends():
    # 1000~1100 and 1100~1200, but 1000 and 1200 are more than 15% apart.
    fields = dict(street="Rua Exemplo", number="50", lat=LAT, lon=LON, area_m2=60, bedrooms=2)
    a = item(source="alpha", sid="1", rent=1000, **fields)
    b = item(source="beta", sid="2", rent=1100, **fields)
    c = item(source="gamma", sid="3", rent=1200, **fields)
    groups = group([a, b, c])
    assert not any({"alpha:1", "gamma:3"} <= set(g.keys) for g in groups)


def test_unit_numbers_keep_units_apart():
    from househunter.dedup import unit_of

    assert normalize_street("Rua Exemplo", "100/301") == "rua exemplo 100"
    assert unit_of("100/301") == "301" and unit_of("100 apto 302") == "302"
    assert unit_of("100") is None and unit_of(None) is None
    fields = dict(street="Rua Exemplo", lat=LAT, lon=LON, area_m2=60, bedrooms=2, rent=1500)
    a = item(source="alpha", sid="1", number="100/301", **fields)
    b = item(source="beta", sid="2", number="100/302", **fields)
    assert same_property(a, b) is None
    assert len({g.building for g in group([a, b])}) == 1  # same building, two units


def test_copied_building_text_with_different_floors_stays_apart():
    base = TEXT + " Apartamento no {} andar, com vista."
    fields = dict(
        street="Rua Exemplo", number="100", lat=LAT, lon=LON, area_m2=60, bedrooms=2, rent=1500
    )
    a = item(base.format("3º"), source="alpha", sid="3", **fields)
    b = item(base.format("5º"), source="alpha", sid="4", **fields)
    c = item(base.format("5º"), source="beta", sid="9", **fields)
    assert same_property(a, b) is None and same_property(a, c) is None
    assert same_property(b, c) is not None


def test_same_site_text_needs_stated_area_and_rent():
    fields = dict(street="Rua Exemplo", number="100", lat=LAT, lon=LON, bedrooms=2)
    a = item(TEXT, source="alpha", sid="5", **fields)
    b = item(TEXT, source="alpha", sid="6", **fields)
    assert same_property(a, b) is None


def test_buildings_do_not_chain_across_neighbors():
    step = 35 / 111_320  # 35 m in degrees of latitude
    a = item(source="alpha", sid="1", lat=LAT, lon=LON, bedrooms=1, area_m2=40)
    b = item(source="beta", sid="2", lat=LAT + step, lon=LON, bedrooms=2, area_m2=70)
    c = item(source="gamma", sid="3", lat=LAT + 2 * step, lon=LON, bedrooms=3, area_m2=90)
    ids = {g.keys[0]: g.building for g in group([a, b, c])}
    assert ids["alpha:1"] != ids["gamma:3"]


def test_unlocated_text_match_does_not_depend_on_the_number_of_listings():
    pair = [
        item(TEXT, source="alpha", sid="x1", area_m2=61, bedrooms=2, rent=1500),
        item(TEXT, source="beta", sid="x2", area_m2=61, bedrooms=2, rent=1500),
    ]
    filler = _dataset(700)  # 2,100 listings: the bucketed path
    groups = group(pair + filler)
    assert any(set(g.keys) == {"alpha:x1", "beta:x2"} for g in groups)


def test_titles_in_street_names_are_expanded():
    assert normalize_street("Av. Dr. Exemplo", "10") == normalize_street(
        "Avenida Doutor Exemplo", "10"
    )


def _dataset(properties: int) -> list[Item]:
    items = []
    for k in range(properties):
        fields = dict(
            street="Rua Exemplo",
            number=str(k + 1),
            lat=LAT + k * 0.002,
            lon=LON,
            bedrooms=2,
            area_m2=50 + (k % 30),
            rent=1500 + k,
        )
        text = " ".join(f"palavra{k}x{w}" for w in range(20))
        for site in ("alpha", "beta", "gamma"):
            items.append(item(text, source=site, sid=str(k), **fields))
    return items


def test_determinism_with_shuffled_input():
    items = _dataset(20)
    expected = group(items)
    shuffled = list(items)
    random.Random(7).shuffle(shuffled)
    assert group(shuffled) == expected
    assert len(expected) == 20
    assert all(len(g.keys) == 3 for g in expected)


def test_300_items_under_one_second():
    items = _dataset(100)
    assert len(items) == 300
    start = time.perf_counter()
    groups = group(items)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0
    assert len(groups) == 100


def test_a_bridge_listing_never_merges_two_units_of_one_site():
    # Two different units of one building on site A, and one listing on site B
    # that matches both: B joins one of them, never both into one group.
    a1 = Listing(
        source="a",
        source_id="1",
        url="https://a.example.org/1",
        street="Rua Exemplo",
        number="10",
        area_m2=60,
        bedrooms=2,
        rent=1500,
    )
    a2 = Listing(
        source="a",
        source_id="2",
        url="https://a.example.org/2",
        street="Rua Exemplo",
        number="10",
        area_m2=62,
        bedrooms=2,
        rent=1550,
    )
    b1 = Listing(
        source="b",
        source_id="1",
        url="https://b.example.org/1",
        street="Rua Exemplo",
        number="10",
        area_m2=61,
        bedrooms=2,
        rent=1520,
    )
    groups = group([Item(a1), Item(a2), Item(b1)])
    assert not any({"a:1", "a:2"} <= set(g.keys) for g in groups)
    assert len({g.building for g in groups}) == 1  # still one building


def test_a_bridge_never_joins_different_bedrooms_through_unknowns():
    x = Listing(
        source="a",
        source_id="1",
        url="https://a.example.org/1",
        street="Rua Exemplo",
        number="20",
        area_m2=70,
        bedrooms=2,
    )
    y = Listing(
        source="b",
        source_id="1",
        url="https://b.example.org/1",
        street="Rua Exemplo",
        number="20",
        area_m2=70,
        bedrooms=None,
    )
    z = Listing(
        source="c",
        source_id="1",
        url="https://c.example.org/1",
        street="Rua Exemplo",
        number="20",
        area_m2=70,
        bedrooms=3,
    )
    groups = group([Item(x), Item(y), Item(z)])
    assert not any({"a:1", "c:1"} <= set(g.keys) for g in groups)


# --- sale prices (buy searches) -------------------------------------------------


def test_sale_prices_agree_within_the_rent_tolerance_across_sites():
    # Same building and area, no rents. 15 % of 400 000 is 60 000.
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, area_m2=61, bedrooms=2)
    a = item(source="alpha", sid="1", sale_price=400000, **fields)
    close = item(source="beta", sid="9", sale_price=340000, **fields)  # 60 000 apart: agrees
    far = item(source="beta", sid="8", sale_price=300000, **fields)  # 100 000 apart: conflicts
    assert same_property(a, close) == "same building, area 61/61 m²"
    assert same_property(a, far) is None


def test_a_repost_on_one_site_needs_the_same_sale_price():
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, area_m2=61, bedrooms=2)
    a = item(TEXT, source="alpha", sid="1", sale_price=400000, **fields)
    same = item(TEXT, source="alpha", sid="2", sale_price=400000, **fields)
    other = item(TEXT, source="alpha", sid="3", sale_price=390000, **fields)
    (only,) = group([a, same])
    assert only.reasons == ("same text 1.00",)
    assert same_property(a, other) is None


def test_a_repost_with_equal_rent_still_joins_without_sale_prices():
    fields = dict(street="Rua Exemplo", number="120", lat=LAT, lon=LON, area_m2=61, bedrooms=2)
    a = item(TEXT, source="alpha", sid="1", rent=1800, **fields)
    b = item(TEXT, source="alpha", sid="2", rent=1800, **fields)
    assert same_property(a, b) == "same text 1.00"


def test_an_ad_for_rent_never_joins_an_ad_for_sale():
    # A rent page imported into a purchase search keeps its price only in extra.
    sale = item(source="alpha", sid="1", sale_price=400000.0, area_m2=70.0, lat=LAT, lon=LON)
    same = dict(source="beta", sid="2", area_m2=70.0, lat=LAT, lon=LON)
    rent = item(**same, extra={"price_other_kind": {"rent": 2500.0}})
    assert same_property(sale, rent) is None
    assert same_property(sale, item(**same)) is not None  # no price at all still joins
