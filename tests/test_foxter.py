"""Foxter collector: invented pages in the site's shape, no network."""

from __future__ import annotations

import json

import pytest

from househunter.collectors import foxter as fx
from househunter.collectors.base import CollectorError, Search
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing


def item(code, price="300.000,00", **changes):
    base = {
        "code": code,
        "city": "Cidade Exemplo",
        "district": "Bairro Exemplo",
        "place": "Rua Inventada",
        "price": price,
        "areaPrivate": "70",
        "bedrooms": 2,
        "bathrooms": 1,
        "parkingSpaces": 1,
        "iptu": "R$ 600,00",
        "condominiumAmountValue": "R$ 1.234,00",
        "type": "Apartamento",
        "title": "Apartamento Exemplo \n\tcom 2 dormitórios",
        "images": {"baseUrl": "x", "data": [{"etag": f"Product/{code}/pictures/a.jpg"}]},
    }
    return {**base, **changes}


def html(props):
    data = json.dumps({"props": {"pageProps": props}})
    script = f'<script id="__NEXT_DATA__" type="application/json">{data}</script>'
    return f"<html><body>{script}</body></html>"


class Site:
    """Answers searches over a list of (code, price, neighborhood slug, area), 24
    at a time. The area may be left out (70 m²)."""

    def __init__(self, homes, ignore_price=False, ignore_places=False, ignore_area=False):
        self.homes = [(*home, 70)[:4] for home in homes]
        self.ignore_area = ignore_area
        self.ignore_price = ignore_price
        self.ignore_places = ignore_places
        self.urls = []

    def transport(self, url, headers, timeout, max_bytes):
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, b"User-agent: *\nDisallow: /api\n")
        self.urls.append(url)
        words = url.split("/")
        price = next((w for w in words if w.startswith("entre-")), None)
        low, high = (int(price.split("-")[1]), int(price.split("-")[3])) if price else (0, 10**9)
        place = next((w for w in words if w.startswith(("no-bairro-", "nos-bairros-"))), None)
        places = place.split("-", 2)[2].split("-ou-") if place else []
        area = next((w for w in words if w.startswith("com-")), None)
        small, large = (int(area.split("-")[1]), int(area.split("-")[3])) if area else (0, 10**9)
        hits = [h for h in self.homes if low <= h[1] <= high and (not places or h[2] in places)]
        hits = [h for h in hits if small <= h[3] <= large]
        applied = {"districts": [] if self.ignore_places else places}
        if price and not self.ignore_price:
            applied.update(startPrice=low, endPrice=high)
        if area and not self.ignore_area:
            applied.update(startArea=small, endArea=large)
        brazilian = str.maketrans(",.", ".,")
        shown = [
            item(c, f"{p:,.2f}".translate(brazilian), areaPrivate=str(m).replace(".", ","))
            for c, p, _, m in hits[:24]
        ]
        props = {"total": len(hits), "results": shown, "filter": applied}
        return RawResponse(200, url, {}, html(props).encode())

    def client(self, cap=1000):
        now = [0.0]
        return PoliteClient(
            delay_seconds=2,
            max_requests_per_host=cap,
            transport=self.transport,
            clock=lambda: now[0],
            sleep=lambda s: now.__setitem__(0, now[0] + s),
        )


def search(**changes):
    base = dict(
        mode="buy",
        max_price=350000,
        min_bedrooms=2,
        property_types=("apartment",),
        settings={"location": "cidade-exemplo-rs"},
    )
    return Search(**{**base, **changes})


def test_search_address_has_the_site_words_in_order():
    part = fx._Part(places=("Mont'Serrat", "Bairro Exemplo"), high=350000)
    url = fx.search_url(search(), part)
    assert url == (
        "https://www.foxterciaimobiliaria.com.br/imoveis/a-venda/em-cidade-exemplo-rs/"
        "apartamento-ou-apartamento-garden/nos-bairros-mont-serrat-ou-bairro-exemplo/"
        "entre-0-e-350000/2+quartos"
    )
    part = fx._Part(places=("Vila",), low=5, high=9, small=40, large=50)
    one = fx.search_url(search(min_bedrooms=1, property_types=("other",)), part)
    assert one.endswith(
        "/em-cidade-exemplo-rs/residencial/no-bairro-vila/entre-5-e-9/com-40-a-50-m2"
    )


def test_result_fields():
    home = fx.from_result(item(7, condominiumAmountValue="R$ 0,01", parkingSpaces=0))
    assert home.key == "foxter:7" and home.url.endswith("/imovel/7")
    assert home.sale_price == 300000 and home.rent is None
    assert home.condo_fee is None  # a token amount
    assert home.property_tax is None and home.extra["property_tax_stated"] == 600
    assert home.title == "Apartamento Exemplo com 2 dormitórios"
    assert home.lat is None and home.parking_spaces == 0
    assert home.photo_url.endswith("/wm/Product/7/pictures/a.jpg")


def test_every_listing_is_read_by_splitting_the_area():
    homes = [(i, 200000, "a", 25 + i / 2) for i in range(1, 201)]
    homes += [(901, 200000, "a", 0), (902, 200000, "a", 1000)]
    site = Site(homes)
    result = fx.FoxterCollector().collect(site.client(), search())
    assert result.complete, result.note
    assert {x.source_id for x in result.listings} == {str(h[0]) for h in homes}
    assert len(site.urls) < 40
    # Nothing covers a home above the site's own limit once the search is split.
    beyond = fx.FoxterCollector().collect(
        Site([*homes, (903, 200000, "a", 1500)]).client(), search()
    )
    assert not beyond.complete and "read 202 of 203" in beyond.note


def test_area_limits_always_shrink_the_range():
    for small, large in [(0, 1000), (0, 2), (0, 21), (19, 21), (20, 22), (998, 1000), (60, 63)]:
        for parts in range(2, 9):
            limits = fx._area_limits(small, large, parts)
            assert limits == sorted(set(limits)) and len(limits) >= 3
            assert (limits[0], limits[-1]) == (small, large)


def test_every_listing_is_read_by_splitting_the_price():
    homes = [(i, 100000 + 1777 * i, "a") for i in range(1, 131)]
    homes.append((999, 200000.5, "a"))  # cents: never between two ranges
    site = Site(homes)
    result = fx.FoxterCollector().collect(site.client(), search())
    assert result.complete, result.note
    assert {x.source_id for x in result.listings} == {str(h[0]) for h in homes}
    assert len(site.urls) < 60
    assert not any("/api" in url or "page=" in url for url in site.urls)


def test_many_alike_are_split_by_neighborhood_then_reported():
    homes = [(i, 200000, "bairro-a" if i % 2 else "bairro-b") for i in range(1, 41)]
    names = ("Bairro A", "Bairro B")
    result = fx.FoxterCollector().collect(Site(homes).client(), search(neighborhoods=names))
    assert result.complete, result.note
    alone = fx.FoxterCollector().collect(
        Site([(i, 200000, "bairro-a") for i in range(40)]).client(),
        search(neighborhoods=("Bairro A",)),
    )
    assert not alone.complete and "40 results reported, 24 read" in alone.note


@pytest.mark.parametrize("ignored", [{"ignore_price": True}, {"ignore_places": True}])
def test_a_filter_the_site_did_not_apply_stops_the_run(ignored):
    site = Site([(1, 200000, "bairro-a")], **ignored)
    result = fx.FoxterCollector().collect(site.client(), search(neighborhoods=("Bairro A",)))
    assert not result.complete and "did not apply" in result.note
    assert result.listings == [] and len(site.urls) == 1


def test_an_area_the_site_did_not_apply_stops_the_run():
    site = Site([(i, 200000, "a", 30 + i) for i in range(40)], ignore_area=True)
    result = fx.FoxterCollector().collect(site.client(), search())
    assert not result.complete and "did not apply the area" in result.note
    assert len(site.urls) == 2


def test_without_a_maximum_price_only_the_area_is_split():
    site = Site([(i, 200000, "a", 30 + i) for i in range(60)])
    result = fx.FoxterCollector().collect(site.client(), search(max_price=None))
    assert result.complete, result.note
    alike = Site([(i, 200000 + i, "a") for i in range(60)])
    result = fx.FoxterCollector().collect(alike.client(), search(max_price=None))
    assert not result.complete and "60 results reported" in result.note


def test_two_spellings_of_a_neighborhood_are_one():
    site = Site([(1, 200000, "bairro-a")])
    names = ("Bairro A", "bairro a", "—")
    result = fx.FoxterCollector().collect(site.client(), search(neighborhoods=names))
    assert result.complete and "/no-bairro-bairro-a/" in site.urls[0]


def test_a_skipped_result_keeps_the_run_partial():
    def transport(url, headers, timeout, max_bytes):
        if url.endswith("/robots.txt"):
            return RawResponse(404, url, {}, b"")
        shown = [item(1), item(None)]
        applied = {"startPrice": 0, "endPrice": 350000}
        props = {"total": 1, "results": shown, "filter": applied}
        return RawResponse(200, url, {}, html(props).encode())

    client = PoliteClient(
        delay_seconds=2, max_requests_per_host=5, transport=transport, sleep=lambda s: None
    )
    result = fx.FoxterCollector().collect(client, search())
    assert len(result.listings) == 1
    assert not result.complete and "skipped a result" in result.note


def test_a_limit_of_searches_ends_the_run(monkeypatch):
    monkeypatch.setattr(fx, "MAX_SEARCHES", 3)
    site = Site([(i, 200000, "a", 30 + i) for i in range(200)])
    result = fx.FoxterCollector().collect(site.client(), search())
    assert not result.complete and "more than 3 searches" in result.note
    assert len(site.urls) == 3 and result.listings


def test_the_request_cap_keeps_what_was_read():
    homes = [(i, 100000 + 1000 * i, "a") for i in range(200)]
    result = fx.FoxterCollector().collect(Site(homes).client(cap=4), search())
    assert not result.complete and "request cap" in result.note and result.listings


def test_rent_is_not_searched():
    site = Site([])
    result = fx.FoxterCollector().collect(site.client(), search(mode="rent"))
    assert not result.complete and "only sells" in result.note and site.urls == []


PRODUCT = {
    "code": 7,
    "unavailable": False,
    "description": "<p>Texto &uacute;til.</p><p>Outra<br>linha.</p>",
    "type": "Apartamento",
    "bedroomsNumber": 2,
    "bathrooms": "1 banheiro",
    "parkingSpaces": "1 vaga",
    "areaPrivate": 54,
    "iptu": "R$ 650,00 IPTU Anual*",
    "features": ["Sacada"],
    "developmentFeatures": ["Elevador"],
    "city": "Cidade Exemplo",
    "district": "Bairro Exemplo",
    "placeType": "Rua",
    "place": "Inventada",
    "placeNumber": 12,
    "saleValue": "261.250,00",
    "condominiumAmountValue": "R$ 399,00 Condomínio*",
    "geolocation": [-51.2, -30.04],
    "lat": -30.09,
    "lng": -51.29,
    "h1": "Apartamento",
}


def test_listing_page():
    page = fx.parse_listing_page(html({"product": PRODUCT}))
    home = page.listing
    assert page.page_code == "7" and not page.removed
    assert page.description == "Texto útil.\nOutra\nlinha."
    assert page.site_features == ("sacada", "elevador")
    assert (home.sale_price, home.condo_fee, home.area_m2) == (261250, 399, 54)
    assert (home.bedrooms, home.bathrooms, home.parking_spaces) == (2, 1, 1)
    assert (home.street, home.number) == ("Rua Inventada", "12")
    # The building's point, never the other one, which is hundreds of meters away.
    assert (home.lat, home.lon) == (-30.04, -51.2)


def test_listing_page_without_the_building_point_has_no_coordinates():
    page = fx.parse_listing_page(html({"product": {**PRODUCT, "geolocation": None}}))
    assert page.listing.lat is None and page.listing.lon is None


def test_unavailable_and_broken_pages():
    gone = fx.parse_listing_page(html({"product": {**PRODUCT, "unavailable": True}}))
    assert gone.removed and gone.page_code == "7"
    with pytest.raises(CollectorError, match="no listing"):
        fx.parse_listing_page(html({}))
    with pytest.raises(CollectorError, match="no page data"):
        fx.parse_listing_page("<html></html>")


@pytest.mark.parametrize("status,removed", [(404, True), (410, True), (500, None)])
def test_read_status(status, removed):
    def transport(url, headers, timeout, max_bytes):
        return RawResponse(200 if url.endswith("robots.txt") else status, url, {}, b"")

    client = PoliteClient(
        delay_seconds=2, max_requests_per_host=5, transport=transport, sleep=lambda s: None
    )
    home = Listing(source="foxter", source_id="7", url=fx.BASE_URL + "/imovel/7")
    if removed:
        assert fx.FoxterCollector().read(client, home).removed
    else:
        with pytest.raises(CollectorError, match="HTTP 500"):
            fx.FoxterCollector().read(client, home)
