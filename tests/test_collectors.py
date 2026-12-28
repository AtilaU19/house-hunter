"""Collectors against fake sites.

The fake sites reproduce only the *structure* of each real site's search pages
(where the data sits and how it is written). Every value is invented: no real
address, listing code, agency or person appears here.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from househunter import collectors
from househunter.collect import run_collection
from househunter.collectors import COLLECTORS, Search, base
from househunter.collectors import auxiliadora as aux
from househunter.collectors import guarida as gu
from househunter.collectors.base import (
    coordinates,
    count,
    money,
    number,
    property_type,
    slug,
    unlisted_fees,
)
from househunter.config import Tier, load_config
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
ROBOTS = b"User-agent: *\nAllow: /\n"


# -- a fake web that answers by URL ---------------------------------------------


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

    def client(self, **kw) -> PoliteClient:
        options = dict(
            delay_seconds=2,
            max_requests_per_host=500,
            transport=self.transport,
            clock=lambda: self.t,
            sleep=self._sleep,
            now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
        )
        options.update(kw)
        return PoliteClient(**options)

    def _sleep(self, seconds):
        self.t += seconds


def html_page(body: str) -> RawResponse:
    return RawResponse(200, "", {"content-type": "text/html; charset=utf-8"}, body.encode())


def rent_search(**kw) -> Search:
    options = dict(
        mode="rent",
        max_price=2500,
        min_bedrooms=2,
        property_types=("apartment",),
        settings={"location": "cidade-exemplo"},
    )
    options.update(kw)
    return Search(**options)


# -- Guarida: __NEXT_DATA__, 15 per page, no page parameter ----------------------


def guarida_item(i: int, rent: int, **over) -> dict:
    item = {
        "negocio": "alugar",
        "tipo": {"slug": "apartamento", "nome": "Apartamento"},
        "codigo": str(9000 + i),
        "titulo": f"Apartamento exemplo {i}",
        "endereco": "Bairro Exemplo, Cidade Exemplo - RS",
        "logradouro": f"Rua Exemplo, {100 + i} ",
        "latitude": "-30.0100000",
        "longitude": "-51.2000000",
        "valores": {
            "valor": f"R$ {rent:,}".replace(",", "."),
            "condominio": "R$ 300",
            "iptu": "",
            "seguroFogo": "R$ 375",
            "servico": "R$ 39",
            "total": "R$ 9.999",
        },
        "fotos": [{"url": "https://img.example.org/1.jpg"}],
        "propriedades": [
            {"slug": "dormitorios", "valor": "2"},
            {"slug": "banheiro", "valor": "1"},
            {"slug": "area", "valor": "61"},
        ],
        "caracteristicas": {"imovel": ["sacada"], "condominio": []},
        "url": f"/imovel/alugar/bairro-exemplo-cidade-exemplo-rs/apartamento/{9000 + i}",
    }
    item.update(over)
    return item


def guarida_html(items, total) -> str:
    data = {
        "props": {
            "pageProps": {
                "search": {
                    "imoveis": items,
                    "paginacao": {"pagina": 1, "porPagina": 15, "total": total},
                }
            }
        }
    }
    return (
        '<html><body><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(data)
        + "</script></body></html>"
    )


def guarida_site(
    rents: list[int],
    *,
    areas: list[int] | None = None,
    honors_order: bool = True,
    blocks: str | None = None,
    no_url: tuple[int, ...] = (),
) -> FakeSite:
    """A fake Guarida: filters by price, shows 15 per search, and honors the
    smallest/largest area orders (listing i has area ``areas[i]``, by default
    40 + i m²). ``blocks`` names an order answered with HTTP 403; listings in
    ``no_url`` have no link."""
    areas = areas or [40 + i for i in range(len(rents))]
    inventory = []
    for i, rent in enumerate(rents):
        item = guarida_item(i, rent, **({"url": ""} if i in no_url else {}))
        item["propriedades"] = [
            p if p["slug"] != "area" else {"slug": "area", "valor": str(areas[i])}
            for p in item["propriedades"]
        ]
        inventory.append((areas[i], rent, item))

    def pages(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        order = q.get("ordenacao")
        if order is not None and order == blocks:
            return RawResponse(403, url, {}, b"forbidden")
        low, high = int(q.get("valorMinimo", 0)), int(q.get("valorMaximo", 10**9))
        found = [(area, item) for area, rent, item in inventory if low <= rent <= high]
        if honors_order and order == "menor-area":
            found.sort(key=lambda pair: pair[0])
        elif honors_order and order == "maior-area":
            found.sort(key=lambda pair: -pair[0])
        items = [item for _, item in found]
        return html_page(guarida_html(items[:15], len(items)))

    return FakeSite(pages)


def test_guarida_small_search_reads_everything_in_one_request():
    site = guarida_site([1200, 1500, 2100])
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert result.complete and result.reported_total == 3
    assert len(result.listings) == 3
    assert [c for c in site.calls if "robots" not in c] == [
        "https://guarida.com.br/busca/alugar/residencial/cidade-exemplo/apartamento"
        "?valorMaximo=2500&quartos=2"
    ]


def test_guarida_splits_price_ranges_until_each_fits_one_page():
    rents = [800 + 37 * i for i in range(46)]  # 46 listings, 15 per page
    site = guarida_site(rents)
    result = gu.GuaridaCollector().collect(site.client(), rent_search(max_price=2600))
    assert result.complete, result.note
    assert len(result.listings) == 46
    assert len(site.calls) < 20


def test_guarida_same_price_on_two_pages_is_read_by_area_orders():
    site = guarida_site([1500] * 20)
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert result.complete, result.note
    assert len(result.listings) == 20
    orders = [c for c in site.calls if "ordenacao=" in c]
    assert len(orders) == 2  # smallest and largest area


@pytest.mark.parametrize(
    "options",
    [{"areas": [60] * 20}, {"honors_order": False}],
    ids=["same-area", "order-ignored"],
)
def test_guarida_tie_the_orders_cannot_separate_is_partial(options):
    site = guarida_site([1500] * 20, **options)
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete
    assert "20 results at R$ 1500: read 15 of them" in result.note
    assert len(result.listings) == 15


def test_guarida_tie_blocked_midway_keeps_what_was_read():
    site = guarida_site([1000, 1500] + [1500] * 19, blocks="maior-area")
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete
    assert result.note.startswith("stopped:")
    assert len(result.listings) == 16  # R$ 1000 and the 15 by smallest area


def test_guarida_tied_result_without_link_is_not_counted_as_read():
    site = guarida_site([1500] * 16, no_url=(0,))
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete
    assert "16 results at R$ 1500: read 15 of them" in result.note
    assert result.note.count("skipped a result") == 1
    assert len(result.listings) == 15


def test_guarida_same_price_beyond_two_pages_is_partial():
    site = guarida_site([1500] * 35)
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete
    assert "35 results at R$ 1500: read 30 of them" in result.note
    assert len(result.listings) == 30  # what was read is kept


def test_guarida_halves_that_do_not_add_up_are_partial():
    # A rent with cents falls between two whole-real ranges.
    rents = [800 + 37 * i for i in range(20)]

    def pages(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        low, high = int(q.get("valorMinimo", 0)), int(q.get("valorMaximo", 10**9))
        found = [guarida_item(i, r) for i, r in enumerate(rents) if low <= r <= high]
        total = len(found) + (1 if (low, high) == (0, 2500) else 0)
        return html_page(guarida_html(found[:15], total))

    result = gu.GuaridaCollector().collect(FakeSite(pages).client(), rent_search())
    assert not result.complete and "add up to" in result.note


def test_guarida_listing_fields_and_missing_values():
    listing = gu.to_listing(guarida_item(1, 1500))
    assert listing.key == "guarida:9001"
    assert listing.url.startswith("https://guarida.com.br/imovel/alugar/")
    # Service fee 39 plus the yearly fire insurance 375 spread over 12 months.
    assert (listing.rent, listing.condo_fee, listing.other_fees) == (1500, 300, 70.25)
    assert listing.property_tax is None  # empty on the page: not informed, not 0
    assert listing.parking_spaces is None  # no "vaga" property: not informed
    assert (listing.street, listing.number) == ("Rua Exemplo", "101")
    assert (listing.neighborhood, listing.city) == ("Bairro Exemplo", "Cidade Exemplo")
    assert (listing.bedrooms, listing.bathrooms, listing.area_m2) == (2, 1, 61)
    assert listing.property_type == "apartment"
    assert listing.extra["total_reported"] == 9999
    assert listing.extra["fire_insurance"] == 375


def test_guarida_fire_insurance_is_a_monthly_share_of_the_other_fees():
    item = guarida_item(1, 1500)
    item["valores"]["seguroFogo"] = "R$ 1.000"
    listing = gu.to_listing(item)
    assert listing.other_fees == round(39 + 1000 / 12, 2)  # 122.33
    assert listing.extra["fire_insurance"] == 1000  # the yearly amount, as stated


def test_guarida_insurance_without_a_service_fee_is_not_partial():
    item = guarida_item(1, 1500)
    item["valores"]["servico"] = ""
    listing = gu.to_listing(item)
    assert listing.other_fees is None  # the sum would be partial: not informed
    assert listing.extra["fire_insurance"] == 375


def test_guarida_zero_service_fee_is_not_informed_even_with_insurance():
    item = guarida_item(1, 1500)
    item["valores"]["servico"] = "R$ 0"
    listing = gu.to_listing(item)
    assert listing.other_fees is None
    assert listing.extra["zero_reported"] == ["other_fees"]


@pytest.mark.parametrize("insurance", [None, "R$ 0"])
def test_guarida_service_fee_without_insurance_is_not_the_whole(insurance):
    item = guarida_item(1, 1500)
    if insurance is None:
        del item["valores"]["seguroFogo"]
    else:
        item["valores"]["seguroFogo"] = insurance
    listing = gu.to_listing(item)
    assert listing.other_fees is None  # a zero is not trusted: to confirm


def test_guarida_zero_coordinates_are_missing():
    listing = gu.to_listing(guarida_item(1, 1500, latitude="0", longitude="0"))
    assert listing.lat is None and listing.lon is None


def test_guarida_no_results_and_broken_pages():
    empty = '<script id="__NEXT_DATA__">{"props": {"pageProps": {"search": null}}}</script>'
    assert gu.parse_search_page(empty) == (0, [])
    with pytest.raises(gu.CollectorError):
        gu.parse_search_page("<html>no data</html>")
    site = FakeSite(lambda url: html_page("<html>changed layout</html>"))
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete and "__NEXT_DATA__" in result.note


def test_guarida_block_keeps_what_was_read():
    rents = [800 + 37 * i for i in range(46)]
    inner = guarida_site(rents)
    seen = {"n": 0}

    def pages(url):
        seen["n"] += 1
        if seen["n"] > 2:
            return RawResponse(429, url, {}, b"")
        return inner.pages(url)

    result = gu.GuaridaCollector().collect(FakeSite(pages).client(), rent_search(max_price=2600))
    assert not result.complete and "429" in result.note
    assert result.listings  # the pages read before the block are kept


def test_guarida_buy_is_not_supported_yet():
    site = guarida_site([1500])
    result = gu.GuaridaCollector().collect(site.client(), rent_search(mode="buy"))
    assert not result.complete and "only rent" in result.note
    assert site.calls == []


# -- Auxiliadora: streamed page data + JSON-LD, 22 per page, page=N -------------------


def aux_item(i: int, rent: int, **over) -> dict:
    item = {
        "codigo": str(5000 + i),
        "link": f"https://www.auxiliadorapredial.com.br/imovel/aluguel/{5000 + i}/exemplo",
        "titulo": None,
        "categoria": {"nome": "Apartamento", "slug": "apartamento"},
        "dormitorios": "2",
        "banheiros": 1,
        "vagas": "1",
        "suites": "0",
        "areaPrivativa": 55.5,
        "valores": {
            "valor": rent,
            "valorCondominio": 400,
            "valorIptu": 0,
            "valorTotal": rent + 400,
        },
        "endereco": {
            "cidade": {"nome": "Cidade Exemplo"},
            "bairro": {"nome": "Bairro Exemplo"},
            "tipoEndereco": "Rua",
            "logradouro": "Exemplo",
            "numero": str(10 + i),
        },
        "coordenadas": "-30.02,-51.21",
        # Present on the real page; must never be read or stored.
        "agencia": {"nome": "Agência Exemplo", "email": "agencia@example.org"},
        "corretor": {"nome": "Pessoa Exemplo", "telefone": "00 0000-0000"},
    }
    item.update(over)
    return item


def aux_html(items, total, *, page_data=True, ld=True) -> str:
    stream = (
        '0:{"buildId":"x"}\n'
        + '5:["$","$L6",null,{"initialData":'
        + json.dumps(items)
        + ',"initialParams":{"page":1,"quartos":2},"totalItems":'
        + str(total)
        + "}]\n"
    )
    middle = len(stream) // 2  # the stream arrives in several chunks
    chunks = [stream[:middle], stream[middle:]] if page_data else ['0:{"buildId":"x"}\n']
    scripts = "".join(f"<script>self.__next_f.push([1,{json.dumps(c)}])</script>" for c in chunks)
    graph = [
        {
            "@type": "RealEstateListing",
            "identifier": it["codigo"],
            "url": it["link"],
            "offers": [
                {
                    "price": (it["valores"] or {}).get("valor"),
                    "itemOffered": {
                        "address": {
                            "streetAddress": "Exemplo",
                            "addressLocality": "Cidade Exemplo",
                        },
                        "geo": {"latitude": "-30.02", "longitude": "-51.21"},
                        "floorSize": {"value": 55.5},
                        "numberOfBedrooms": 2,
                        "numberOfBathroomsTotal": 1,
                        "amenityFeature": [{"name": "Vagas de Garagem", "value": "1"}],
                        "accommodationCategory": "Apartamento",
                    },
                }
            ],
        }
        for it in items
        if it.get("codigo")  # a banner has no listing in the JSON-LD
    ]
    ld_block = (
        '<script type="application/ld+json">' + json.dumps({"@graph": graph}) + "</script>"
        if ld
        else ""
    )
    return f"<html><head>{ld_block}</head><body>{scripts}</body></html>"


def aux_site(n: int, **html_kw) -> FakeSite:
    inventory = [aux_item(i, 1000 + i) for i in range(n)]

    def pages(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        page = int(q.get("page", 1))
        chunk = inventory[(page - 1) * 22 : page * 22]
        return html_page(aux_html(chunk, n, **html_kw))

    return FakeSite(pages)


def test_auxiliadora_reads_every_page():
    site = aux_site(50)
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert result.complete and result.reported_total == 50 and len(result.listings) == 50
    pages = [c for c in site.calls if "robots" not in c]
    assert len(pages) == 3
    assert pages[0] == (
        "https://www.auxiliadorapredial.com.br/alugar/residencial/cidade-exemplo"
        "?quartos=2&valorMax=2500"
    )
    assert pages[1].endswith("&page=2")


def test_auxiliadora_listing_fields_and_no_personal_data():
    _, listings, problems = aux.parse_search_page(aux_html([aux_item(1, 1800)], 1))
    assert problems == []
    (listing,) = listings
    assert listing.key == "auxiliadora:5001"
    # IPTU written as 0: not trusted, kept as not informed and noted.
    assert (listing.rent, listing.condo_fee, listing.property_tax) == (1800, 400, None)
    assert listing.extra["zero_reported"] == ["property_tax"]
    assert (listing.street, listing.number) == ("Rua Exemplo", "11")
    assert (listing.lat, listing.lon) == (-30.02, -51.21)
    assert listing.parking_spaces == 1 and listing.area_m2 == 55.5
    dumped = json.dumps(listing.to_dict(), ensure_ascii=False)
    for private in ("Agência Exemplo", "agencia@example.org", "Pessoa Exemplo", "0000-0000"):
        assert private not in dumped


def test_auxiliadora_falls_back_to_json_ld():
    total, listings, _ = aux.parse_search_page(aux_html([aux_item(1, 1800)], 1, page_data=False))
    assert total is None
    (listing,) = listings
    assert listing.rent == 1800 and listing.condo_fee is None  # not on the JSON-LD
    assert listing.parking_spaces == 1


def test_auxiliadora_without_a_reported_total_is_partial():
    site = aux_site(10, page_data=False)
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert len(result.listings) == 10
    assert not result.complete and "did not say" in result.note


def test_auxiliadora_fewer_than_reported_is_partial():
    def pages(url):
        return html_page(aux_html([aux_item(1, 1800)], 30))  # every page repeats one ad

    result = aux.AuxiliadoraCollector().collect(FakeSite(pages).client(), rent_search())
    assert not result.complete and "read 1 of 30" in result.note


@pytest.mark.parametrize(
    "total, condo, tax, expected",
    [
        (2039, 400, 100, 39.0),  # the total leaves the service fee
        (2000, 400, 100, 0.0),  # the total closes: no other fee
        (2000.5, 400, 100, 0.0),  # within R$ 1 counts as closed
        (1000, 400, 100, None),  # the parts exceed the total: inconsistent
        (None, 400, 100, None),  # no total stated
        (2039, 0, 100, None),  # condominium printed as 0: not trusted
        (2039, 400, 0, None),  # property tax printed as 0: not trusted
    ],
)
def test_auxiliadora_other_fees_are_what_the_total_leaves(total, condo, tax, expected):
    item = aux_item(
        1,
        1500,
        valores={"valor": 1500, "valorCondominio": condo, "valorIptu": tax, "valorTotal": total},
    )
    assert aux.from_page_data(item).other_fees == expected


def test_auxiliadora_other_fees_stay_unknown_when_the_site_prints_no_tax():
    listing = aux.from_page_data(aux_item(1, 1500))  # the default item prints IPTU 0
    assert listing.other_fees is None and listing.property_tax is None


def aux_typed_site(inventory: dict[str, list], totals: dict[str, int] | None = None, *, block=None):
    """Searches filtered by tipoImovel; ``inventory`` maps the site's type word
    to the listings it holds. ``block`` names one type answered with HTTP 403."""
    totals = totals or {}

    def pages(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        kind = q.get("tipoImovel")
        if block and kind == block:
            return RawResponse(403, url, {}, b"forbidden")
        chunk = inventory.get(kind, [])
        return html_page(aux_html(chunk, totals.get(kind, len(chunk))))

    return FakeSite(pages)


def aux_kind(code: int, slug: str) -> dict:
    return aux_item(code, 900 + code, categoria={"nome": slug.title(), "slug": slug})


def aux_kinds_requested(site) -> list:
    return [parse_qs(urlsplit(c).query).get("tipoImovel") for c in site.calls if "robots" not in c]


def test_auxiliadora_one_search_per_type_that_has_a_filter():
    inventory = {
        "cobertura": [aux_kind(i, "cobertura") for i in range(3)],
        "kitnet-jk": [aux_kind(20 + i, "kitnet-jk") for i in range(2)],
    }
    site = aux_typed_site(inventory)
    search = rent_search(property_types=("penthouse", "studio"))
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert result.complete, result.note
    assert len(result.listings) == 5 and result.reported_total == 5
    assert aux_kinds_requested(site) == [["cobertura"], ["kitnet-jk"]]


@pytest.mark.parametrize("types", [("apartment",), ("house",), ("apartment", "studio")])
def test_auxiliadora_apartments_are_searched_without_a_type_filter(types):
    # The site files garden apartments under a type of their own, which its
    # "apartamento" filter leaves out: the run would look complete without them.
    inventory = {None: [aux_kind(1, "apartamento"), aux_kind(2, "apartamento-garden")]}
    site = aux_typed_site(inventory)
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search(property_types=types))
    assert result.complete and aux_kinds_requested(site) == [None]
    assert [x.property_type for x in result.listings] == ["apartment", "apartment"]


def test_auxiliadora_block_in_one_type_stops_the_rest():
    site = aux_typed_site({}, block="cobertura")
    search = rent_search(property_types=("penthouse", "studio"))
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert not result.complete and "penthouse: stopped on page 1" in result.note
    assert aux_kinds_requested(site) == [["cobertura"]]  # the studio search never ran


def test_auxiliadora_a_type_short_of_its_total_is_named():
    inventory = {
        "cobertura": [aux_kind(i, "cobertura") for i in range(2)],
        "kitnet-jk": [aux_kind(30, "kitnet-jk")],
    }
    site = aux_typed_site(inventory, totals={"kitnet-jk": 2})
    search = rent_search(property_types=("penthouse", "studio"))
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert not result.complete and result.reported_total == 4  # 2 + 2 as stated
    assert result.note == "studio: read 1 of 2 listings"


def test_auxiliadora_type_without_a_site_filter_uses_one_unfiltered_search():
    site = aux_site(3)
    search = rent_search(property_types=("apartment", "other"))
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert result.complete and len(result.listings) == 3
    first = [c for c in site.calls if "robots" not in c][0]
    assert "tipoImovel" not in first


def test_auxiliadora_request_cap_keeps_what_was_read():
    site = aux_site(100)
    result = aux.AuxiliadoraCollector().collect(site.client(max_requests_per_host=3), rent_search())
    assert not result.complete and "cap" in result.note
    assert len(result.listings) == 44  # robots.txt + 2 pages


# -- helpers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("R$ 1.500", 1500),
        ("R$ 1.234,56", 1234.56),
        ("R$ 290", 290),
        ("R$ 0", 0),
        ("1500.50", 1500.5),
        ("R$ 12.5", 12.5),
        ("1,234.56", None),  # ambiguous: not guessed
        ("R$ 1.500 + R$ 300", None),
        (["R$ 1.500"], None),
        ({"x": 1}, None),
        (2500, 2500),
        ("", None),
        ("Consulte", None),
        (None, None),
        (True, None),
        (-5, None),
    ],
)
def test_money(raw, expected):
    assert money(raw) == expected


@pytest.mark.parametrize(
    "site_word, expected",
    [
        ("Apartamento Garden", "apartment"),
        ("garden", "apartment"),
        ("Casa Sobrado", "house"),
        ("casa-em-condomínio", "house"),
        ("Casa de Condomínio", "house"),
        ("Studios", "studio"),
        ("Coberturas", "penthouse"),
        ("Casas", "house"),
        ("Flat", "studio"),
        ("Quitinete", "studio"),
        ("Kitnet Jk", "studio"),
        ("Sala", "sala"),  # commercial words stay unknown
        ("Loja", "loja"),
        ("Prédio", "prédio"),
        ("Galpão", "galpão"),  # an unknown accented word is kept as it is
    ],
)
def test_property_type_words_fold_accents_and_keep_unknown_words(site_word, expected):
    assert property_type(site_word) == expected


@pytest.mark.parametrize(
    "total, rent, condo, tax, expected",
    [
        (2000, 1500, 300, 0, 200.0),  # the rest is other fees
        (2000, 1500, 300, 100, 100.0),
        (2000, 1500, 300, 0.5, 199.5),
        (2000.4, 1500, 300, 200, 0.0),  # within R$ 1: closed
        (1999.5, 1500, 300, 200, 0.0),
        (1000, 1500, 300, 0, None),  # the parts exceed the total
        (None, 1500, 300, 0, None),
        (2000, None, 300, 0, None),
        (2000, 1500, None, 0, None),
        (2000, 1500, 300, None, None),
        ("R$ 2.000", 1500, 300, 0, 200.0),
        (2000.333, 1500, 300, 0.001, 200.33),
    ],
)
def test_unlisted_fees(total, rent, condo, tax, expected):
    assert unlisted_fees(total, rent, condo, tax) == expected


def test_other_helpers():
    assert number("62,48") == 62.48 and number("68") == 68 and number("") is None
    assert number("1.250") == 1250 and number("62.48") == 62.48 and number({"x": 1}) is None
    assert count("2") == 2 and count("2 dormitórios") == 2 and count("dois") is None
    assert count(2.5) is None and count(True) is None and count("2,5") is None
    assert count("2 a 3") is None
    assert count("-1") is None and money("R$ -5") is None
    assert number("Área - 68") == 68
    assert coordinates("-30.1", "-51.2") == (-30.1, -51.2)
    assert coordinates("0", "0") == (None, None)
    assert coordinates("0", "-51.2") == (None, None) and coordinates("-30.1", "0") == (None, None)
    assert coordinates("abc", "1") == (None, None) and coordinates("-95", "0") == (None, None)
    assert property_type("Apartamento") == "apartment" and property_type("galpão") == "galpão"


def two_sites():
    """The example configuration with the two sites the fake web answers for."""
    cfg = load_config(ROOT / "config" / "example.yaml")
    return replace(cfg, sources=("guarida", "auxiliadora"))


# -- the collection step ---------------------------------------------------------------


def test_run_collection_records_runs_and_skips_sites_without_collector(tmp_path):
    cfg = two_sites()
    assert set(cfg.sources) <= set(COLLECTORS)
    gu_site = guarida_site([1200, 1500])
    au_site = aux_site(3)

    def transport(url, headers, timeout, max_bytes):
        site = gu_site if "guarida" in url else au_site
        return site.transport(url, headers, timeout, max_bytes)

    client = gu_site.client(transport=transport)
    lines: list[str] = []
    with StateStore(tmp_path / "state.sqlite") as store:
        outcomes = run_collection(cfg, client=client, store=store, report=lines.append)
        assert [o.source for o in outcomes] == ["guarida", "auxiliadora"]
        assert all(o.summary and o.summary.complete for o in outcomes)
        assert store.count("active") == 5
    assert any("guarida: 2 listings (complete)" in line for line in lines)

    with pytest.raises(ValueError, match="not in the configuration"):
        run_collection(cfg, sources=["nowhere"], client=client, store=None)


# -- regressions from the stage 2 review -------------------------------------------


def test_guarida_understated_total_is_partial():
    def pages(url):
        return html_page(guarida_html([guarida_item(i, 1000 + i) for i in range(3)], 0))

    result = gu.GuaridaCollector().collect(FakeSite(pages).client(), rent_search())
    assert not result.complete and "reported" in result.note


def test_guarida_total_without_results_does_not_split_forever():
    site = FakeSite(lambda url: html_page(guarida_html([], 500)))
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete and "none shown" in result.note
    assert len([c for c in site.calls if "robots" not in c]) == 1


def test_guarida_negative_total_is_a_layout_problem():
    site = FakeSite(lambda url: html_page(guarida_html([guarida_item(1, 1000)], -1)))
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete and "bad total" in result.note


@pytest.mark.parametrize(
    "override",
    [
        {"propriedades": 5},
        {"propriedades": [{"slug": ["x"], "valor": "2"}]},
        {"caracteristicas": {"imovel": 3}},
        {"valores": "R$ 1.500"},
        {"codigo": None},
        {"tipo": "apartamento"},
    ],
)
def test_guarida_malformed_result_never_escapes(override):
    def pages(url):
        bad = guarida_item(1, 1000, **override)
        return html_page(guarida_html([bad, guarida_item(2, 1200)], 2))

    result = gu.GuaridaCollector().collect(FakeSite(pages).client(), rent_search())
    assert any(listing.source_id == "9002" for listing in result.listings)


def test_guarida_zero_fees_are_not_trusted():
    item = guarida_item(1, 1500)
    item["valores"]["condominio"] = "R$ 0"
    listing = gu.to_listing(item)
    assert listing.condo_fee is None and listing.extra["zero_reported"] == ["condo_fee"]


@pytest.mark.parametrize(
    "override",
    [
        {"endereco": {"bairro": "Centro", "cidade": "Cidade"}},
        {"valores": None},
        {"areaPrivativa": {"x": 1}},
        {"categoria": ["apartamento"]},
        {"coordenadas": 5},
    ],
)
def test_auxiliadora_malformed_result_never_escapes(override):
    html = aux_html([aux_item(1, 1800, **override), aux_item(2, 1900)], 2)
    _, listings, _ = aux.parse_search_page(html)
    assert [x.source_id for x in listings][-1] == "5002"
    if "areaPrivativa" in override:
        assert listings[0].area_m2 is None  # an object is not a number


def test_auxiliadora_bad_json_ld_graph_never_escapes():
    html = '<script type="application/ld+json">{"@graph": 5}</script>'
    assert aux.parse_search_page(html) == (None, [], [])


def test_auxiliadora_total_of_another_widget_is_not_used():
    html = aux_html([aux_item(i, 1000 + i) for i in range(5)], 50)
    widget = '<script>self.__next_f.push([1,"9:{\\"totalItems\\":3}\\n"])</script>'
    total, listings, _ = aux.parse_search_page(widget + html)
    assert total == 50 and len(listings) == 5


def test_auxiliadora_total_below_what_was_read_is_partial():
    site = FakeSite(lambda url: html_page(aux_html([aux_item(i, 1000 + i) for i in range(5)], 0)))
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert not result.complete and "inconsistent" in result.note


def test_auxiliadora_page_data_with_spaces_is_read():
    html = aux_html([aux_item(1, 1800)], 1).replace('\\"initialData\\":', '\\"initialData\\": ')
    total, listings, problems = aux.parse_search_page(html)
    assert (total, len(listings), problems) == (1, 1, [])


def test_auxiliadora_repeated_page_stops_early():
    site = FakeSite(lambda url: html_page(aux_html([aux_item(1, 1800)], 30)))
    aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert len([c for c in site.calls if "robots" not in c]) == 2


def test_auxiliadora_page_limit_is_named(monkeypatch):
    monkeypatch.setattr(aux, "MAX_PAGES", 2)
    site = aux_site(100, page_data=False)
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert not result.complete and "limit of 2 pages" in result.note


def test_auxiliadora_block_is_partial():
    site = FakeSite(lambda url: RawResponse(429, url, {}, b""))
    result = aux.AuxiliadoraCollector().collect(site.client(), rent_search())
    assert not result.complete and "429" in result.note and result.listings == []


def test_robots_disallow_is_partial_not_a_crash():
    site = FakeSite(lambda url: html_page(""))
    site.transport = lambda url, h, t, m: RawResponse(200, url, {}, b"User-agent: *\nDisallow: /\n")
    result = gu.GuaridaCollector().collect(site.client(), rent_search())
    assert not result.complete and "does not allow" in result.note


def test_search_pages_are_never_cached(tmp_path):
    site = aux_site(3)
    client = site.client(cache_dir=tmp_path)
    aux.AuxiliadoraCollector().collect(client, rent_search())
    aux.AuxiliadoraCollector().collect(client, rent_search())
    assert not list(tmp_path.rglob("*.body"))  # raw pages hold agents' contacts
    assert len([c for c in site.calls if "robots" not in c]) == 2  # no stale reuse


def test_location_is_escaped_in_urls():
    search = rent_search(settings={"location": "cidade exemplo/x?y"})
    assert "cidade%20exemplo%2Fx%3Fy" in gu.search_url(search, 0, 2500)
    assert "cidade%20exemplo%2Fx%3Fy" in aux.search_url(search, 1)


def _two_site_transport(gu_site, au_site):
    def transport(url, headers, timeout, max_bytes):
        site = gu_site if "guarida" in url else au_site
        return site.transport(url, headers, timeout, max_bytes)

    return transport


def test_partial_run_marks_nothing_gone(tmp_path):
    cfg = two_sites()
    gu_site, au_site = guarida_site([1200, 1500]), aux_site(3)
    client = gu_site.client(transport=_two_site_transport(gu_site, au_site))
    with StateStore(tmp_path / "state.sqlite") as store:
        run_collection(cfg, client=client, store=store, report=lambda _: None)
        blocked = FakeSite(lambda url: RawResponse(429, url, {}, b""))
        client = blocked.client()
        outcomes = run_collection(cfg, client=client, store=store, report=lambda _: None)
        assert all(not o.summary.complete for o in outcomes)
        assert store.count("active") == 5 and store.count("gone") == 0


def test_failing_collector_does_not_stop_the_others(tmp_path, monkeypatch):
    cfg = two_sites()

    def boom(self, client, search):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(gu.GuaridaCollector, "collect", boom)
    gu_site, au_site = guarida_site([1200]), aux_site(3)
    client = gu_site.client(transport=_two_site_transport(gu_site, au_site))
    with StateStore(tmp_path / "state.sqlite") as store:
        outcomes = run_collection(cfg, client=client, store=store, report=lambda _: None)
        first, second = outcomes
        assert not first.summary.complete and "collector failed" in first.summary.note
        assert second.summary.complete and store.count("active") == 3


def test_repeated_sources_run_once(tmp_path):
    cfg = two_sites()
    au_site = aux_site(2)
    with StateStore(tmp_path / "state.sqlite") as store:
        outcomes = run_collection(
            cfg,
            sources=["auxiliadora", "auxiliadora"],
            client=au_site.client(),
            store=store,
            report=lambda _: None,
        )
    assert len(outcomes) == 1


def test_cli_collect_without_any_collector_exits_1(tmp_path, capsys, monkeypatch):
    from househunter import collect

    monkeypatch.setattr(collect, "collector_for", lambda source, settings: None)
    import shutil

    import yaml

    from househunter.cli import main

    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    data["sources"] = ["guarida"]
    data["data_dir"] = str(tmp_path / "data")
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "regions")
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert main(["-c", str(path), "collect"]) == 1
    assert "no collector yet" in capsys.readouterr().out


def test_collection_stores_a_default_point_as_unknown(tmp_path):
    from househunter.read import OUTSIDE_KEY

    cfg = two_sites()
    inventory = [aux_item(1, 1800, coordenadas="-13.90108184065817,-50.713421874999995")]

    def pages(url):
        return html_page(aux_html(inventory, 1))

    with StateStore(tmp_path / "state.sqlite") as store:
        run_collection(
            cfg,
            sources=["auxiliadora"],
            client=FakeSite(pages).client(),
            store=store,
            report=lambda _: None,
        )
        stored = store.get("auxiliadora:5001")
    assert stored.lat is None and stored.lon is None
    assert stored.extra[OUTSIDE_KEY] == [-13.90108184065817, -50.713421874999995]


# -- sale searches (buy mode) and neighborhoods: Auxiliadora ------------------------

AUX_SITE = "https://www.auxiliadorapredial.com.br"


def buy_search(**kw) -> Search:
    return rent_search(mode="buy", **kw)


def aux_sale(code: int, price: int, **over) -> dict:
    """A sale result as the page data holds it: ``valor`` is the sale price, the
    IPTU is printed without its period (0.13 is a placeholder, 750 a yearly sum)."""
    item = aux_item(
        code,
        price,
        negocio="venda",
        link=f"{AUX_SITE}/imovel/venda/{5000 + code}/exemplo",
        valores={
            "valor": price,
            "valorCondominio": 400,
            "valorIptu": 750,
            "valorTotal": price + 1150,
        },
    )
    item.update(over)
    return item


def aux_by_path(inventory: dict[str, list], totals=None, *, block: str | None = None):
    """Searches answered by their path, which holds the neighborhood. ``block``
    names one path answered with HTTP 429."""
    totals = totals or {}

    def pages(url):
        parts = urlsplit(url)
        if block and parts.path == block:
            return RawResponse(429, url, {}, b"")
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        page = int(q.get("page", 1))
        found = inventory.get(parts.path, [])
        chunk = found[(page - 1) * 22 : page * 22]
        return html_page(aux_html(chunk, totals.get(parts.path, len(found))))

    return FakeSite(pages)


def aux_paths(site) -> list[str]:
    return [urlsplit(c).path for c in site.calls if "robots" not in c]


def test_auxiliadora_sale_search_reads_sale_prices_and_no_rent():
    site = aux_by_path(
        {"/comprar/residencial/cidade-exemplo": [aux_sale(1, 300000), aux_sale(2, 450000)]}
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), buy_search())
    assert result.complete, result.note
    assert result.reported_total == 2 and len(result.listings) == 2
    for listing in result.listings:
        assert listing.rent is None and listing.sale_price in (300000, 450000)
        assert listing.condo_fee == 400
        assert listing.property_tax is None and listing.other_fees is None
        assert listing.extra["property_tax_stated"] == 750
        assert "total_reported" not in listing.extra
        assert listing.url.startswith(f"{AUX_SITE}/imovel/venda/")
    assert aux_paths(site) == ["/comprar/residencial/cidade-exemplo"]


def test_auxiliadora_sale_url_without_a_link_is_the_sale_address():
    listing = aux.from_page_data(aux_sale(3, 300000, link=None), "buy")
    assert listing.url == f"{AUX_SITE}/imovel/venda/5003"


def test_auxiliadora_sale_zero_price_is_not_informed():
    listing = aux.from_page_data(aux_sale(4, 0), "buy")
    assert listing.sale_price is None
    assert listing.extra["zero_reported"] == ["sale_price"]


@pytest.mark.parametrize(
    "printed, stated",
    [(0.13, 0.13), (750, 750), (0, None), (None, None)],
)
def test_auxiliadora_sale_iptu_is_kept_only_as_stated(printed, stated):
    listing = aux.from_page_data(
        aux_sale(
            5,
            300000,
            valores={"valor": 300000, "valorCondominio": 400, "valorIptu": printed},
        ),
        "buy",
    )
    assert listing.property_tax is None and listing.other_fees is None
    assert listing.extra.get("property_tax_stated") == stated


def test_auxiliadora_sale_listing_inside_a_rent_search_is_refused():
    _, listings, problems = aux.parse_search_page(aux_html([aux_sale(1, 300000)], 1), "rent")
    assert listings == []
    assert problems == [
        "skipped a result: CollectorError: result 5001 is a buy listing inside a rent search"
    ]


def test_auxiliadora_rent_listing_inside_a_sale_search_is_refused():
    inventory = {
        "/comprar/residencial/cidade-exemplo": [
            aux_sale(1, 300000),
            aux_item(2, 1800),  # no "negocio": the link says aluguel
            aux_item(3, 1900, negocio="aluguel", link=f"{AUX_SITE}/imovel/aluguel/5003/x"),
        ]
    }
    result = aux.AuxiliadoraCollector().collect(aux_by_path(inventory).client(), buy_search())
    assert [x.source_id for x in result.listings] == ["5001"]
    assert not result.complete
    assert "result 5002 is a rent listing inside a buy search" in result.note
    assert "result 5003 is a rent listing inside a buy search" in result.note


def test_auxiliadora_kind_comes_from_the_link_when_negocio_is_absent():
    link_only = aux_sale(6, 300000, negocio=None)
    _, listings, problems = aux.parse_search_page(aux_html([link_only], 1), "buy")
    assert problems == [] and listings[0].sale_price == 300000


def test_auxiliadora_result_saying_neither_is_a_problem_in_a_sale_search():
    unknown = aux_item(7, 1800, negocio=None, link=f"{AUX_SITE}/imovel/codigo/5007")
    _, listings, problems = aux.parse_search_page(aux_html([unknown], 1), "buy")
    assert listings == []
    assert problems == [
        "skipped a result: CollectorError: result 5007 does not say whether it is for sale or rent"
    ]
    # In a rent search the same result keeps the old behaviour: a rent.
    _, listings, problems = aux.parse_search_page(aux_html([unknown], 1), "rent")
    assert problems == [] and listings[0].rent == 1800


def test_auxiliadora_json_ld_fallback_puts_a_sale_price_in_sale_price():
    html = aux_html([aux_sale(1, 300000)], 1, page_data=False)
    _, listings, problems = aux.parse_search_page(html, "buy")
    assert problems == []
    (listing,) = listings
    assert listing.sale_price == 300000 and listing.rent is None
    assert listing.url == f"{AUX_SITE}/imovel/venda/5001/exemplo"


def test_auxiliadora_json_ld_rent_inside_a_sale_search_is_refused():
    html = aux_html([aux_item(1, 1800)], 1, page_data=False)
    _, listings, problems = aux.parse_search_page(html, "buy")
    assert listings == []
    assert problems == [
        "skipped a result: CollectorError: result 5001 is a rent listing inside a buy search"
    ]


def test_auxiliadora_banner_is_skipped_without_a_problem():
    banner = {"codigo": None, "negocio": None, "urlBanner": f"{AUX_SITE}/seja-um-corretor"}
    html = aux_html([aux_sale(1, 300000), banner, aux_sale(2, 310000)], 2)
    total, listings, problems = aux.parse_search_page(html, "buy")
    assert problems == [] and total == 2
    assert [x.source_id for x in listings] == ["5001", "5002"]
    site = aux_by_path(
        {"/comprar/residencial/cidade-exemplo": [aux_sale(1, 300000), banner, aux_sale(2, 310000)]},
        totals={"/comprar/residencial/cidade-exemplo": 2},  # the banner is not a listing
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), buy_search())
    assert result.complete and result.note == ""


def test_auxiliadora_object_with_neither_code_nor_banner_is_a_problem():
    stray = {"titulo": "sem codigo", "negocio": "venda", "urlBanner": None}
    _, listings, problems = aux.parse_search_page(aux_html([aux_sale(1, 300000), stray], 2), "buy")
    assert [x.source_id for x in listings] == ["5001"]
    assert problems == ["skipped a result: CollectorError: a result without code"]


def test_auxiliadora_neighborhood_searches_each_have_their_own_total():
    search = buy_search(neighborhoods=("Bairro Exemplo", "Vila Exemplo"))
    site = aux_by_path(
        {
            "/comprar/residencial/cidade-exemplo+bairro-exemplo": [
                aux_sale(1, 300000),
                aux_sale(2, 310000),
            ],
            "/comprar/residencial/cidade-exemplo+vila-exemplo": [aux_sale(3, 320000)],
        }
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert result.complete, result.note
    assert sorted(x.source_id for x in result.listings) == ["5001", "5002", "5003"]
    assert result.reported_total == 3
    assert aux_paths(site) == [
        "/comprar/residencial/cidade-exemplo+bairro-exemplo",
        "/comprar/residencial/cidade-exemplo+vila-exemplo",
    ]


def test_auxiliadora_neighborhood_short_of_its_total_is_named():
    search = buy_search(neighborhoods=("Bairro Exemplo", "Vila Exemplo"))
    site = aux_by_path(
        {
            "/comprar/residencial/cidade-exemplo+bairro-exemplo": [aux_sale(1, 300000)],
            "/comprar/residencial/cidade-exemplo+vila-exemplo": [aux_sale(3, 320000)],
        },
        totals={"/comprar/residencial/cidade-exemplo+vila-exemplo": 2},
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert not result.complete
    assert result.note == "all types in Vila Exemplo: read 1 of 2 listings"


def test_auxiliadora_block_in_the_second_neighborhood_stops_the_rest():
    search = buy_search(neighborhoods=("Bairro Exemplo", "Vila Exemplo", "Terceiro Exemplo"))
    site = aux_by_path(
        {"/comprar/residencial/cidade-exemplo+bairro-exemplo": [aux_sale(1, 300000)]},
        block="/comprar/residencial/cidade-exemplo+vila-exemplo",
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert not result.complete
    assert "all types in Vila Exemplo: stopped on page 1" in result.note
    assert [x.source_id for x in result.listings] == ["5001"]  # kept, not complete
    assert aux_paths(site) == [
        "/comprar/residencial/cidade-exemplo+bairro-exemplo",
        "/comprar/residencial/cidade-exemplo+vila-exemplo",
    ]  # the third neighborhood never ran


def test_auxiliadora_rent_search_can_be_limited_to_neighborhoods_too():
    site = aux_by_path({"/alugar/residencial/cidade-exemplo+bairro-exemplo": [aux_item(1, 1800)]})
    result = aux.AuxiliadoraCollector().collect(
        site.client(), rent_search(neighborhoods=("Bairro Exemplo",))
    )
    assert result.complete and len(result.listings) == 1
    assert aux_paths(site) == ["/alugar/residencial/cidade-exemplo+bairro-exemplo"]


def test_auxiliadora_without_neighborhoods_is_one_city_wide_sale_search():
    site = aux_by_path({"/comprar/residencial/cidade-exemplo": [aux_sale(1, 300000)]})
    aux.AuxiliadoraCollector().collect(site.client(), buy_search())
    urls = [c for c in site.calls if "robots" not in c]
    assert len(urls) == 1 and "+" not in urlsplit(urls[0]).path


def test_auxiliadora_types_times_neighborhoods_are_each_one_search():
    site = FakeSite(lambda url: html_page(aux_html([], 0)))
    search = buy_search(
        property_types=("penthouse", "studio"),
        neighborhoods=("Bairro Exemplo", "Vila Exemplo"),
    )
    result = aux.AuxiliadoraCollector().collect(site.client(), search)
    assert result.complete and result.reported_total == 0
    requested = [
        (parse_qs(urlsplit(c).query).get("tipoImovel"), urlsplit(c).path)
        for c in site.calls
        if "robots" not in c
    ]
    assert requested == [
        (["cobertura"], "/comprar/residencial/cidade-exemplo+bairro-exemplo"),
        (["cobertura"], "/comprar/residencial/cidade-exemplo+vila-exemplo"),
        (["kitnet-jk"], "/comprar/residencial/cidade-exemplo+bairro-exemplo"),
        (["kitnet-jk"], "/comprar/residencial/cidade-exemplo+vila-exemplo"),
    ]


def test_auxiliadora_sale_search_url_carries_the_neighborhood_slug():
    search = buy_search(settings={"location": "cidade-exemplo"})
    assert aux.search_url(search, 1, None, "Mont'Serrat") == (
        f"{AUX_SITE}/comprar/residencial/cidade-exemplo+mont-serrat?quartos=2&valorMax=2500"
    )
    assert aux.search_url(search, 2, None, "Mont'Serrat").endswith(
        "+mont-serrat?quartos=2&valorMax=2500&page=2"
    )


def test_auxiliadora_sale_listing_page_fills_sale_price_never_rent():
    item = aux_sale(1, 300000)
    obj = dict(item, caracteristicaImovel=[{"slug": "sacada", "valor": 1}], descricao="Texto.")
    stream = "0:" + json.dumps({"page": obj}) + "\n"
    html = (
        f"<html><body><script>self.__next_f.push([1,{json.dumps(stream)}])</script></body></html>"
    )
    page = aux.parse_listing_page(html, "5001")
    assert page.page_code == "5001" and page.site_features == ("sacada",)
    assert page.listing.sale_price == 300000 and page.listing.rent is None
    assert page.listing.property_tax is None
    assert page.listing.extra["property_tax_stated"] == 750


def test_auxiliadora_read_of_a_sale_listing_keeps_the_price_as_sale():
    obj = dict(aux_sale(1, 300000), caracteristicaImovel=[], descricao="Texto.")
    stream = "0:" + json.dumps({"page": obj}) + "\n"
    html = (
        f"<html><body><script>self.__next_f.push([1,{json.dumps(stream)}])</script></body></html>"
    )
    site = FakeSite(lambda url: html_page(html))
    listing = Listing(source="auxiliadora", source_id="5001", url=f"{AUX_SITE}/imovel/venda/5001")
    page = aux.AuxiliadoraCollector().read(site.client(), listing)
    assert page.page_code == "5001"
    assert page.listing.sale_price == 300000 and page.listing.rent is None


def split_page(*text_parts, code="5001"):
    """The site's second page layout: the listing's object in separate parts."""
    parts = {
        "a": {
            "codigoImovel": code,
            "caracteristicasImovel": [
                {"slug": "areaPrivativa", "texto": "60 m²"},
                {"slug": "area-de-servico", "texto": "Área de serviço"},
            ],
        },
        "b": list(text_parts),
        "similar": {"codigo": "9", "link": "x", "caracteristicaImovel": [], "descricao": "Outro."},
    }
    stream = "0:" + json.dumps(parts) + "\n"
    script = f"self.__next_f.push([1,{json.dumps(stream)}])"
    return f"<html><body><script>{script}</script></body></html>"


TEXT_PART = {
    "categoriaSlug": "apartamento",
    "descricao": "Texto do anúncio.",
    "caracteristicasCondominio": [{"nome": "Playground", "slug": "playground"}],
    "empreendimento": {"descricao": "Texto do prédio.", "caracteristicas": []},
}


def test_auxiliadora_second_page_layout_is_read():
    page = aux.parse_listing_page(split_page(TEXT_PART), "5001")
    assert page.description == "Texto do anúncio."
    assert page.site_features == ("area-de-servico", "playground")
    assert page.page_code == "5001"
    assert page.listing is None  # the prices of the search result stay


def test_auxiliadora_second_layout_of_another_listing_is_an_error():
    with pytest.raises(base.CollectorError, match="not found"):
        aux.parse_listing_page(split_page(TEXT_PART, code="7"), "5001")


def test_auxiliadora_second_layout_never_picks_between_two_descriptions():
    page = aux.parse_listing_page(split_page(TEXT_PART, TEXT_PART), "5001")
    assert page.description is None and page.site_features == ("area-de-servico",)


# -- neighborhood names and the search's configuration ------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Mont'Serrat", "mont-serrat"),
        ("Setor Novo Exemplo", "setor-novo-exemplo"),
        ("Três Figueiras", "tres-figueiras"),
        ("  Setor   Histórico ", "setor-historico"),
        ("Vila-Exemplo (norte)", "vila-exemplo-norte"),
        ("Ñandú", "nandu"),
        ("", ""),
    ],
)
def test_slug_removes_accents_and_joins_words_with_hyphens(name, expected):
    assert slug(name) == expected


def search_config(tiers, only=True, mode="rent"):
    """The example configuration with the tiers given (the flag is read by name,
    so a configuration without it counts as off)."""
    base = load_config(ROOT / "config" / "example.yaml")
    values = dict(mode=mode, filters=base.filters, region=base.region, tiers=tiers)
    if only is not None:
        values["only_listed_neighborhoods"] = only
    return SimpleNamespace(**values)


def test_search_neighborhoods_are_every_tier_name_once_in_order():
    tiers = (
        Tier("P1", neighborhoods=("Bairro Exemplo", "Mont'Serrat")),
        Tier("P2", neighborhoods=("Mont'Serrat", "Vila Exemplo")),
    )
    search = Search.from_config(search_config(tiers), "auxiliadora")
    assert search.neighborhoods == ("Bairro Exemplo", "Mont'Serrat", "Vila Exemplo")


def test_search_neighborhoods_are_empty_with_a_catch_all_tier():
    tiers = (Tier("P1", neighborhoods=("Bairro Exemplo",)), Tier("P3"))
    assert Search.from_config(search_config(tiers), "auxiliadora").neighborhoods == ()


def test_search_neighborhoods_are_empty_for_a_place_tier():
    tiers = (Tier("P1", neighborhoods=("Bairro Exemplo",)), Tier("P2", near_place="Centro"))
    assert Search.from_config(search_config(tiers), "auxiliadora").neighborhoods == ()


def test_search_neighborhoods_need_the_flag_and_a_missing_flag_is_off():
    tiers = (Tier("P1", neighborhoods=("Bairro Exemplo",)),)
    assert Search.from_config(search_config(tiers, only=False), "auxiliadora").neighborhoods == ()
    assert Search.from_config(search_config(tiers, only=None), "auxiliadora").neighborhoods == ()
    cfg = load_config(ROOT / "config" / "example.yaml")
    assert Search.from_config(cfg, "auxiliadora").neighborhoods == ()


def test_search_carries_the_mode_of_the_configuration():
    tiers = (Tier("P1", neighborhoods=("Bairro Exemplo",)),)
    search = Search.from_config(search_config(tiers, mode="buy"), "auxiliadora")
    assert search.mode == "buy" and search.neighborhoods == ("Bairro Exemplo",)


def test_supports_mode_says_which_searches_a_site_can_run():
    assert collectors.supports_mode("guarida", {}, "rent") is True
    assert collectors.supports_mode("guarida", {}, "buy") is False
    assert collectors.supports_mode("leindecker", {}, "buy") is True
    assert collectors.supports_mode("agency", {"platform": "jetimob"}, "buy") is False
    assert collectors.supports_mode("agency", {}, "buy") is None  # no collector


@pytest.mark.parametrize("value", [0, 0.01, "R$ 0,01", 1, "1,00", 4.99])
def test_token_amounts_are_not_informed(value):
    zeros: list[str] = []
    assert base.stated_fee(value, "condo_fee", zeros) is None
    assert zeros == ["condo_fee"]


def test_small_but_possible_amounts_are_kept():
    zeros: list[str] = []
    assert base.stated_fee("R$ 5,00", "property_tax", zeros) == 5.0
    assert base.stated_fee(None, "condo_fee", zeros) is None
    assert zeros == []  # missing is not a zero


@pytest.mark.parametrize(
    "value,expected", [(0, None), (0.01, None), ("1", None), ("18 m²", 18.0), ("62,48", 62.48)]
)
def test_floor_area_refuses_token_values(value, expected):
    assert base.floor_area(value) == expected
