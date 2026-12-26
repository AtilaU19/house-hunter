"""Jetimob platform collector against fake pages.

The fake pages reproduce only the structure of the real ones (a Next.js page
data stream, prices in cents, a listing object written once with references
and once in full). Every value is invented: codes, streets and the site's
address are examples.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from househunter.collectors import collector_for
from househunter.collectors import jetimob as jt
from househunter.collectors.base import APPROXIMATE_KEY, CollectorError, Search
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing
from househunter.read import current

ROBOTS = b"User-agent: *\nAllow: /\n"
BASE = "https://imoveis.example.org"
SETTINGS = {"platform": "jetimob", "base_url": BASE, "state": "estado-exemplo", "city": "cidade"}
BBOX = (-30.27, -51.31, -29.93, -51.01)


def site() -> jt.Site:
    return jt.Site("agencia", SETTINGS)


def rent_search(**kw) -> Search:
    options = dict(
        mode="rent",
        max_price=2500,
        min_bedrooms=2,
        property_types=("apartment",),
        settings=dict(SETTINGS),
    )
    options.update(kw)
    return Search(**options)


# -- fake pages -----------------------------------------------------------------


def flight_html(*rows: str) -> str:
    """A page whose Next.js stream carries ``rows`` (each pushed as one chunk)."""
    pushes = "".join(f"<script>self.__next_f.push([1,{json.dumps(row)}])</script>" for row in rows)
    return f"<html><body>{pushes}</body></html>"


def item(i: int, rent_cents: int | None = 180000, **over) -> dict:
    value = {
        "title": f"Apartamento exemplo {i}",
        "code": f"{1000 + i}-EX",
        "type": "Apartamento",
        "garage": 1,
        "bedrooms": 2,
        "bathrooms": 1,
        "suites": 0,
        "address": {
            "street": "Rua Exemplo",
            "number": None,
            "neighborhood": "Bairro Exemplo",
            "city": "Cidade",
            "coordinate": {"latitude": "-30.0300000000", "longitude": "-51.2000000000"},
        },
        "contracts": [
            {
                "id": 2,
                "price": {"currency": "R$", "value": rent_cents},
                "totalPrice": {"currency": "R$", "value": (rent_cents or 0) + 40000},
            }
        ],
        "totalArea": {"measurementUnit": "m²", "value": 90},
        "privateArea": {"measurementUnit": "m²", "value": 61},
        "usefulArea": {"measurementUnit": "m²", "value": None},
        "url": f"/imovel/apartamento-exemplo/{1000 + i}-EX",
        "images": [{"src": f"https://img.example.org/{i}.webp"}],
    }
    value.update(over)
    return value


def search_html(found: list[dict], total: int) -> str:
    state = {"totalItems": total, "items": found}
    # The search state sits inside the query cache of a React element row.
    row = '0:["$","$L1",null,{"state":{"queries":[{"state":{"data":{"pages":[{"data":'
    return flight_html(row + json.dumps(state) + "}]}}}]}}]\n")


def listing_html(
    code: str = "1001-EX",
    approximate: bool = False,
    condo: object = {"currency": "R$", "value": 35000},  # noqa: B006 - never mutated
    iptu: object = {"currency": "R$", "value": 5000},  # noqa: B006 - never mutated
    **over,
) -> str:
    full = item(1, code=code, **over)
    full.pop("url")  # a listing page's object has no link
    full.update(
        description="$3f",
        petFriendly=True,
        iptu=iptu,
        insurance={"currency": "R$", "value": None},
        condominiumValue=condo,
        facilities=[{"label": "Elevador", "value": 1, "slug": "elevador"}],
        condominiumInfrastructure=[{"label": "Portaria", "value": 2, "slug": "portaria-24h"}],
        map={"markers": [{"position": ["-30.03", "-51.2"], "approximateLocation": approximate}]},
    )
    refs = {key: f"${n:x}" for n, key in enumerate(("contracts", "iptu", "condominiumValue"), 80)}
    ref_copy = {**full, **refs}  # the copy made of references, which is not read
    text = "Apartamento claro, com 2 dormitórios e sacada."
    size = len(text.encode("utf-8"))
    return flight_html(
        "1:" + json.dumps(ref_copy) + "\n",
        # A text row follows another row's text with no line break between
        # them, and that text may end in what looks like a row id ("abc").
        "2:T3,abc" + f"3f:T{size:x}," + text,
        '4:["$","div",null,' + json.dumps({"property": full}) + "]\n",
    )


class FakeSite:
    def __init__(self, pages):
        self.pages = pages  # callable(url) -> RawResponse
        self.calls: list[str] = []
        self.t = 0.0

    def transport(self, url, headers, timeout, max_bytes):
        self.calls.append(url)
        self.t += 0.01
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, ROBOTS)
        return self.pages(url)

    def client(self) -> PoliteClient:
        return PoliteClient(
            delay_seconds=2,
            max_requests_per_host=500,
            transport=self.transport,
            clock=lambda: self.t,
            sleep=self._sleep,
            now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
        )

    def _sleep(self, seconds):
        self.t += seconds


def ok(body: str, status: int = 200) -> RawResponse:
    return RawResponse(status, "", {"content-type": "text/html; charset=utf-8"}, body.encode())


def sitemap_xml(urls: list[str], index: bool = False) -> str:
    tag, entry = ("sitemapindex", "sitemap") if index else ("urlset", "url")
    body = "".join(f"<{entry}><loc>{u}</loc></{entry}>" for u in urls)
    return f'<?xml version="1.0" encoding="UTF-8"?><{tag} xmlns="x">{body}</{tag}>'


def search_site(
    n: int,
    *,
    per_page: int = 8,
    total: int | None = None,
    cap: int | None = None,
    sitemap: list[str] | None = None,
) -> FakeSite:
    """``cap``: the most results any search shows; ``sitemap``: the listing
    addresses in the site's sitemap (None: no sitemap, HTTP 404)."""
    inventory = [item(i) for i in range(n)][:cap]

    def pages(url):
        path = urlsplit(url).path
        if path == "/sitemap.xml":
            if sitemap is None:
                return ok("not found", status=404)
            return ok(sitemap_xml([BASE + "/sitemap-imoveis.xml", BASE + "/outro.xml"], True))
        if path == "/sitemap-imoveis.xml":
            return ok(sitemap_xml(sitemap or []))
        query = parse_qs(urlsplit(url).query)
        page = int(query.get("pagina", ["1"])[0])
        found = inventory[(page - 1) * per_page : page * per_page]
        return ok(search_html(found, n if total is None else total))

    return FakeSite(pages)


# -- values ---------------------------------------------------------------------


def test_cents_are_reais_and_zero_is_not_informed():
    assert jt.cents(180000) == 1800.0
    assert jt.cents(12345) == 123.45
    for value in (0, None, -100, "1800", True, float("nan"), float("inf")):
        assert jt.cents(value) is None


def test_site_settings_are_checked():
    s = site()
    assert s.search_url(1) == BASE + "/alugar/estado-exemplo/cidade"
    assert s.search_url(3) == BASE + "/alugar/estado-exemplo/cidade?pagina=3&transacao=alugar"
    for bad in (
        {**SETTINGS, "base_url": "http://imoveis.example.org"},
        {**SETTINGS, "base_url": BASE + "/imoveis"},
        {**SETTINGS, "base_url": ""},
        {**SETTINGS, "state": "Estado Exemplo"},
        {**SETTINGS, "city": "../x"},
        {k: v for k, v in SETTINGS.items() if k != "city"},
    ):
        with pytest.raises(CollectorError):
            jt.Site("agencia", bad)
    assert s.own("/imovel/x/1-EX") == BASE + "/imovel/x/1-EX"
    for outside in ("https://outro.example.org/imovel/1", "http://imoveis.example.org/1"):
        with pytest.raises(CollectorError):
            s.own(outside)


def test_collector_for_names_sites_and_platforms():
    assert collector_for("guarida", {}).name == "guarida"
    agency = collector_for("agencia", SETTINGS)
    assert isinstance(agency, jt.JetimobCollector) and agency.name == "agencia"
    assert collector_for("outra", {"location": "x"}) is None
    with pytest.raises(CollectorError, match="unknown platform"):
        collector_for("outra", {**SETTINGS, "platform": "desconhecida"})
    with pytest.raises(CollectorError, match="base_url"):
        collector_for("outra", {**SETTINGS, "base_url": "ftp://x"})


# -- search pages ---------------------------------------------------------------


def test_search_page_reads_listings_in_reais():
    total, listings, problems = jt.parse_search_page(search_html([item(1)], 40), site())
    assert total == 40 and problems == []
    (x,) = listings
    assert x.source == "agencia" and x.source_id == "1001-EX"
    assert x.url == BASE + "/imovel/apartamento-exemplo/1001-EX"
    assert x.property_type == "apartment"
    assert x.rent == 1800.0 and x.extra["total_reported"] == 2200.0
    assert x.condo_fee is None and x.property_tax is None  # only the listing page says
    assert x.area_m2 == 61.0  # private area, not the total
    assert (x.bedrooms, x.bathrooms, x.parking_spaces) == (2, 1, 1)
    assert (x.lat, x.lon) == (-30.03, -51.2)
    assert x.photo_url == "https://img.example.org/1.webp"


def test_search_page_leaves_unknown_values_empty():
    sale_only = item(2, contracts=[{"id": 1, "price": {"value": 50000000}}])
    no_rent = item(3, rent_cents=None)
    no_area = item(4, privateArea={"value": None}, usefulArea={"value": 55})
    no_point = item(5, address={"street": "Rua Exemplo", "coordinate": {"latitude": "0"}})
    _, listings, _ = jt.parse_search_page(
        search_html([sale_only, no_rent, no_area, no_point], 4), site()
    )
    by_code = {x.source_id: x for x in listings}
    assert by_code["1002-EX"].rent is None
    assert by_code["1003-EX"].rent is None
    assert "total_reported" not in by_code["1003-EX"].extra  # fees alone are not a total
    assert by_code["1004-EX"].area_m2 == 55.0
    assert by_code["1005-EX"].lat is None and by_code["1005-EX"].lon is None


def test_search_page_skips_bad_results_and_refuses_other_hosts():
    bad = [item(1, code=None), item(2, url="https://outro.example.org/imovel/2"), item(3)]
    _, listings, problems = jt.parse_search_page(search_html(bad, 3), site())
    assert [x.source_id for x in listings] == ["1003-EX"]
    assert len(problems) == 2 and all("skipped a result" in p for p in problems)


def test_search_page_without_results_data_is_an_error():
    with pytest.raises(CollectorError):
        jt.parse_search_page("<html>sem dados</html>", site())


# -- collection -----------------------------------------------------------------


def test_collect_reads_every_page_until_the_total():
    fake = search_site(20)
    result = collector_for("agencia", SETTINGS).collect(fake.client(), rent_search())
    assert result.complete, result.note
    assert len(result.listings) == 20 and result.reported_total == 20
    pages = [c for c in fake.calls if not c.endswith("/robots.txt")]
    assert len(pages) == 3
    assert pages[1].endswith("?pagina=2&transacao=alugar")


def test_collect_stops_at_an_empty_page_and_stays_partial():
    fake = search_site(10, total=30)
    result = collector_for("agencia", SETTINGS).collect(fake.client(), rent_search())
    assert not result.complete
    assert len(result.listings) == 10
    assert "read 10 of 30" in result.note


def test_collect_keeps_what_was_read_when_a_page_fails():
    inventory = [item(i) for i in range(8)]

    def pages(url):
        if "pagina=2" in url:
            return ok("erro", status=500)
        return ok(search_html(inventory, 16))

    result = collector_for("agencia", SETTINGS).collect(FakeSite(pages).client(), rent_search())
    assert not result.complete
    assert result.note.startswith("stopped on page 2: HTTP 500")
    assert len(result.listings) == 8


def rental(i: int, words: str = "apartamento-com-2-quartos-para-alugar-bairro-exemplo") -> str:
    return f"{BASE}/imovel/{words}-em-cidade/{1000 + i}-EX"


def test_collect_reads_beyond_the_search_cap_from_the_sitemap():
    addresses = [rental(i) for i in range(20)] + [
        rental(90, "apartamento-com-2-quartos-a-venda-bairro-exemplo"),  # sale
        f"{BASE}/imovel/apartamento-para-alugar-bairro-exemplo-em-outra/91-EX",  # other city
        "https://outro.example.org/imovel/loja-para-alugar-em-cidade/92-EX",  # other host
        rental(93, "loja-para-alugar-64m2-bairro-exemplo"),
    ]
    fake = search_site(20, cap=16, total=21, sitemap=addresses)
    result = collector_for("agencia", SETTINGS).collect(fake.client(), rent_search())
    assert result.complete, result.note
    assert "5 listings from the sitemap" in result.note
    by_code = {x.source_id: x for x in result.listings}
    assert len(by_code) == 21
    assert by_code["1003-EX"].rent == 1800.0  # read in the search: its data is kept
    stub = by_code["1017-EX"]
    assert stub.rent is None and stub.extra == {"from_sitemap": True}
    assert (stub.property_type, stub.bedrooms) == ("apartment", 2)
    assert by_code["1093-EX"].property_type == "loja" and by_code["1093-EX"].bedrooms is None
    assert not {"1090-EX", "91-EX", "92-EX"} & set(by_code)
    assert BASE + "/outro.xml" not in fake.calls  # only the listings' sitemaps


def test_collect_without_sitemap_stays_partial():
    fake = search_site(20, cap=16)
    result = collector_for("agencia", SETTINGS).collect(fake.client(), rent_search())
    assert not result.complete
    assert "sitemap not read: HTTP 404" in result.note and "read 16 of 20" in result.note


def test_sitemap_index_reads_a_limited_number_of_children():
    from househunter.collectors import sitemap as sm

    children = [f"{BASE}/imoveis-{i}.xml" for i in range(sm.MAX_SITEMAPS + 2)]

    def pages(url):
        if url.endswith("/sitemap.xml"):
            return ok(sitemap_xml(children, True))
        return ok(sitemap_xml([url.replace(".xml", "/a&amp;b")]))

    fake = FakeSite(pages)
    urls, problems = sm.page_urls(fake.client(), BASE + "/sitemap.xml", lambda u: True)
    assert len(urls) == sm.MAX_SITEMAPS
    assert urls[0] == f"{BASE}/imoveis-0/a&b"  # entities decoded
    assert problems == [f"read {sm.MAX_SITEMAPS} of {sm.MAX_SITEMAPS + 2} sitemaps"]


def test_collect_only_rent():
    fake = search_site(3)
    result = collector_for("agencia", SETTINGS).collect(fake.client(), rent_search(mode="buy"))
    assert not result.complete and "only rent" in result.note
    assert fake.calls == []


# -- listing pages --------------------------------------------------------------


def test_listing_page_reads_text_fees_and_features():
    page = jt.parse_listing_page(listing_html(), site(), "1001-EX", BASE + "/imovel/x/1001-EX")
    assert page.page_code == "1001-EX"
    assert page.description == "Apartamento claro, com 2 dormitórios e sacada."
    assert page.site_features == ("elevador", "portaria-24h", "aceita-pet")
    x = page.listing
    assert x.url == BASE + "/imovel/x/1001-EX"
    assert (x.rent, x.condo_fee, x.property_tax, x.other_fees) == (1800.0, 350.0, 50.0, None)
    assert (x.lat, x.lon) == (-30.03, -51.2)


def test_listing_page_without_condo_fee_or_with_a_bare_tax():
    page = jt.parse_listing_page(listing_html(condo=None, iptu=5000), site(), "1001-EX", BASE)
    assert page.listing.condo_fee is None and page.listing.property_tax == 50.0
    assert page.description.startswith("Apartamento claro")


def test_listing_page_with_approximate_location_drops_the_point():
    page = jt.parse_listing_page(listing_html(approximate=True), site(), "1001-EX", BASE + "/i/1")
    assert page.listing.lat is None and page.listing.lon is None
    assert page.listing.extra[APPROXIMATE_KEY] is True
    searched = Listing(
        source="agencia", source_id="1001-EX", url=BASE + "/i/1", lat=-30.03, lon=-51.2
    )
    details = {"removed": False, "page_listing": page.listing}
    merged = current(searched, details, BBOX)
    assert merged.lat is None and merged.lon is None
    assert merged.extra[APPROXIMATE_KEY] is True
    exact = replace(page.listing, extra={})
    assert current(searched, {"removed": False, "page_listing": exact}, BBOX).lat == -30.03


def test_listing_page_of_another_listing_or_without_data():
    page = jt.parse_listing_page(listing_html(code="9999-EX"), site(), None, BASE + "/i/1")
    assert page.page_code == "9999-EX"
    with pytest.raises(CollectorError):
        jt.parse_listing_page(listing_html(code="9999-EX"), site(), "1001-EX", BASE + "/i/1")
    with pytest.raises(CollectorError):
        jt.parse_listing_page("<html></html>", site())


def test_read_fetches_only_this_site_and_refuses_errors():
    collector = collector_for("agencia", SETTINGS)
    good = Listing(source="agencia", source_id="1001-EX", url=BASE + "/imovel/x/1001-EX")
    fake = FakeSite(lambda url: ok(listing_html()))
    assert collector.read(fake.client(), good).listing.condo_fee == 350.0
    gone = FakeSite(lambda url: ok("não encontrado", status=404))
    with pytest.raises(CollectorError, match="HTTP 404"):
        collector.read(gone.client(), good)
    other = replace(good, url="https://outro.example.org/imovel/1001-EX")
    with pytest.raises(CollectorError, match="outside"):
        collector.read(fake.client(), other)
