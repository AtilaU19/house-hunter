"""Leindecker collector against fake pages.

The fake pages reproduce only the structure of the real ones (where the data
sits and how it is written). Every value is invented: codes, names and
addresses are examples.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from househunter.collectors import leindecker as ld
from househunter.collectors.base import CollectorError, Search
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing

ROBOTS = b"User-agent: *\nAllow: /\n"
SEARCH_BASE = (
    "https://www.leindecker.com.br/busca/finalidade/alugar/cidade/cidade-exemplo/categorias/"
)
LISTING_URL = "https://www.leindecker.com.br/imovel/locacao/apartamento-exemplo_{code}/"
DUPLEX_URL = SEARCH_BASE + "duplex/"


def category(url: str) -> str:
    return url.split("/categorias/")[1].split("/")[0]


def apartment_calls(site) -> list[str]:
    """The page requests of the "apartamentos" category (not "duplex")."""
    return [url for url in site.page_calls() if category(url) == "apartamentos"]


# -- fake web -------------------------------------------------------------------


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

    def page_calls(self) -> list[str]:
        return [url for url in self.calls if not url.endswith("/robots.txt")]


def response(url: str, status: int, body: str) -> RawResponse:
    return RawResponse(status, url, {"content-type": "text/html; charset=utf-8"}, body.encode())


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


# -- search page builders -------------------------------------------------------


def el(tag, props, key=None):
    """A React element as the flight stream writes it: ["$", tag, key, props]."""
    return ["$", tag, key, props]


def article(
    code,
    *,
    price="R$ 2.249",
    area=70,
    bedrooms=2,
    parking=1,
    tipo="Apartamento",
    bairro="Bairro Exemplo",
    href=None,
):
    href = href or LISTING_URL.format(code=code)
    title = f"{tipo} para alugar com {area}m², {bedrooms} dormitórios no bairro {bairro}"
    sizes = []
    if area is not None:
        sizes.append(el("li", {"children": [area, "m²"]}))
    if bedrooms is not None:
        sizes.append(el("li", {"children": [bedrooms, "dormitórios"]}))
    if parking is not None:
        sizes.append(el("li", {"children": [parking, "vagas"]}))
    values = [el("small", {"children": ["Cód. ", code]})]
    if price is not None:
        values.append(el("span", {"children": price}))
    heading = el("h2", {"children": [tipo, el("b", {"children": bairro})]})
    return el(
        "article",
        {
            "className": "imovel-ld",
            "data-codigo": code,
            "children": [
                el(
                    "figure",
                    {
                        "children": [
                            False,
                            el(
                                "a",
                                {
                                    "href": href,
                                    "title": title,
                                    "children": el("img", {"src": "/img/x.jpg"}),
                                },
                            ),
                            el("span", {"className": "fav-ld", "children": None}),
                        ]
                    },
                ),
                el(
                    "div",
                    {
                        "className": "infos",
                        "children": [
                            el(
                                "div",
                                {
                                    "className": "titulo-card",
                                    "children": [el("a", {"href": href, "children": heading})],
                                },
                            ),
                            el(
                                "a",
                                {
                                    "href": href,
                                    "children": [
                                        el("ul", {"className": "itens-card", "children": sizes}),
                                        el(
                                            "span",
                                            {"className": "valores-card", "children": values},
                                        ),
                                    ],
                                },
                            ),
                        ],
                    },
                ),
            ],
        },
    )


def row(code, **kw) -> str:
    """One flight row: a list item holding the article."""
    return "3e:" + json.dumps(el("li", {"children": article(code, **kw)}, code))


def search_html(rows, pages=()) -> str:
    """A search page: the rows streamed in three pushes (split mid-row), plus the
    pagination links the page shows."""
    stream = "\n".join(rows) + "\n"
    third = max(1, len(stream) // 3)
    chunks = [stream[:third], stream[third : 2 * third], stream[2 * third :]]
    scripts = "".join(
        f"<script>self.__next_f.push([1,{json.dumps(chunk)}])</script>" for chunk in chunks
    )
    links = "".join(f'<a href="{SEARCH_BASE}apartamentos/pagina/{n}/">{n}</a>' for n in pages)
    return f"<html><body>{scripts}{links}</body></html>"


# -- listing page builder -------------------------------------------------------


def listing_html(code="9001", *, with_other_blocks=True, kind="locacao") -> str:
    listing_ld = {
        "@type": "RealEstateListing",
        "identifier": code,
        "url": f"https://www.leindecker.com.br/imovel/{kind}/apartamento-exemplo_{code}/",
        "name": "Apartamento para alugar com 70m², 2 dormitórios",
        "description": "Apartamento claro com vista.<br>Sol da manhã &amp; vista.",
        "address": {"streetAddress": "Bairro Exemplo", "addressLocality": "Cidade Exemplo"},
        "numberOfRooms": 2,
        "floorSize": {"value": 70},
        "offers": {"price": 2249},
    }
    blocks = [listing_ld]
    if with_other_blocks:
        blocks = [
            {"@type": "RealEstateAgent", "identifier": "777", "name": "Imobiliária Exemplo"},
            listing_ld,
            {"@type": "BreadcrumbList", "itemListElement": []},
        ]
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(block, ensure_ascii=False)}</script>'
        for block in blocks
    )
    return f"<html><head>{scripts}</head><body><h1>Apartamento</h1></body></html>"


# -- search_url -----------------------------------------------------------------


def test_search_url_for_a_category_word_and_pages():
    assert ld.search_url(rent_search(), 1, "apartamentos") == SEARCH_BASE + "apartamentos/"
    assert ld.search_url(rent_search(), 2, "duplex") == SEARCH_BASE + "duplex/pagina/2/"
    assert ld.search_url(rent_search(), 1, "casas-em-condominio") == (
        SEARCH_BASE + "casas-em-condominio/"
    )


def test_category_words_one_search_per_word():
    assert ld.category_words(rent_search()) == ("apartamentos", "duplex")
    both = rent_search(property_types=("apartment", "house", "studio", "penthouse"))
    assert ld.category_words(both) == (
        "apartamentos",
        "duplex",
        "casas",
        "casas-em-condominio",
        "studios",
        "coberturas",
    )
    assert ld.category_words(rent_search(property_types=("penthouse",))) == ("coberturas",)


def test_a_type_without_a_word_uses_the_single_all_types_search():
    mixed = rent_search(property_types=("apartment", "other"))
    assert ld.category_words(mixed) == ("imoveis",)
    assert ld.search_url(mixed, 3, "imoveis") == SEARCH_BASE + "imoveis/pagina/3/"


# -- search page parsing --------------------------------------------------------


def test_parses_three_articles_with_ints_and_strings():
    rows = [
        row("9001"),
        "3f:"
        + json.dumps(
            el("li", {"children": article("9002", area="68", bedrooms="2", parking="1")}, "9002")
        ),
        row("9003", area=55, bedrooms=1, parking=0, tipo="Kitnet", bairro="Bairro Outro"),
    ]
    listings, last, problems, _total = ld.parse_search_page(search_html(rows))
    assert problems == []
    assert last is None
    assert [item.source_id for item in listings] == ["9001", "9002", "9003"]
    first = listings[0]
    assert first.source == "leindecker"
    assert first.url == LISTING_URL.format(code="9001")
    assert first.title == "Apartamento para alugar com 70m², 2 dormitórios no bairro Bairro Exemplo"
    assert first.property_type == "apartment"
    assert first.neighborhood == "Bairro Exemplo"
    assert first.city is None
    assert first.rent == 2249.0
    assert first.area_m2 == 70.0
    assert first.bedrooms == 2
    assert first.parking_spaces == 1
    assert first.lat is None and first.lon is None
    second = listings[1]
    assert second.area_m2 == 68.0
    assert second.bedrooms == 2
    assert second.parking_spaces == 1
    third = listings[2]
    assert third.property_type == "studio"
    assert third.neighborhood == "Bairro Outro"
    assert third.bedrooms == 1
    assert third.parking_spaces == 0


def test_missing_price_and_parking_are_none():
    rows = [row("9010", price=None, parking=None, area=None)]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows))
    assert problems == []
    (item,) = listings
    assert item.rent is None
    assert item.parking_spaces is None
    assert item.area_m2 is None
    assert item.extra == {}


def test_consulte_price_is_none():
    listings, _, _, _total = ld.parse_search_page(search_html([row("9011", price="Consulte")]))
    assert listings[0].rent is None
    assert listings[0].extra == {}


def test_zero_price_is_not_informed_and_noted():
    listings, _, problems, _total = ld.parse_search_page(search_html([row("9012", price="R$ 0")]))
    assert problems == []
    assert listings[0].rent is None
    assert listings[0].extra == {"zero_reported": ["rent"]}


def test_malformed_article_is_skipped_with_a_problem():
    bad = el("li", {"children": article("9020", href="https://outro.example/imovel/9020")}, "9020")
    no_code = article("9021")
    no_code[3]["data-codigo"] = None
    rows = [
        "3d:" + json.dumps(bad),
        "3e:" + json.dumps(el("li", {"children": no_code}, "9021")),
        row("9022"),
    ]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows))
    assert [item.source_id for item in listings] == ["9022"]
    assert len(problems) == 2
    assert all(problem.startswith("skipped a result:") for problem in problems)


def test_repeated_code_keeps_the_first():
    rows = [row("9030", price="R$ 2.000"), row("9030", price="R$ 3.000")]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows))
    assert problems == []
    assert len(listings) == 1
    assert listings[0].rent == 2000.0


def test_last_page_is_the_largest_pagination_number():
    listings, last, _, _total = ld.parse_search_page(search_html([row("9040")], pages=(2, 48, 3)))
    assert len(listings) == 1
    assert last == 48


# -- collect --------------------------------------------------------------------


def paged_site(pages_by_number, *, last=None):
    """A site whose "apartamentos" pages are given by number (a page not given
    is empty); the other categories hold no listing and a total of 0."""

    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) != "apartamentos":
            return response(url, 200, search_html([title_row(0)]))
        number = 1
        if "/pagina/" in url:
            number = int(url.split("/pagina/")[1].split("/")[0])
        rows = pages_by_number.get(number, [])
        links = range(2, last + 1) if last else ()
        return response(url, 200, search_html(rows, pages=links))

    return FakeSite(pages)


def test_collect_reads_every_page_up_to_the_last_link():
    site = paged_site(
        {1: [row("9101")], 2: [row("9102")], 3: [row("9103")]},
        last=3,
    )
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert [item.source_id for item in result.listings] == ["9101", "9102", "9103"]
    assert site.page_calls() == [
        SEARCH_BASE + "apartamentos/",
        SEARCH_BASE + "apartamentos/pagina/2/",
        SEARCH_BASE + "apartamentos/pagina/3/",
        DUPLEX_URL,
    ]


def test_collect_stops_on_an_empty_page():
    site = paged_site({1: [row("9201")], 2: []}, last=5)
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert [item.source_id for item in result.listings] == ["9201"]
    assert len(apartment_calls(site)) == 2


def test_collect_without_a_total_is_partial():
    site = paged_site({1: [row("9301")]})
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert result.complete is False and result.reported_total is None
    assert "did not say how many" in result.note


def test_collect_caps_the_pages_of_each_category_and_notes_it():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) != "apartamentos":
            return response(url, 200, search_html([title_row(0)]))
        number = int(url.split("/pagina/")[1].split("/")[0]) if "/pagina/" in url else 1
        return response(url, 200, search_html([row(f"{9400 + number}")], pages=[ld.MAX_PAGES + 1]))

    site = FakeSite(pages)
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert len(apartment_calls(site)) == ld.MAX_PAGES
    assert len(result.listings) == ld.MAX_PAGES
    assert f"apartamentos: stopped at the limit of {ld.MAX_PAGES} pages" in result.note
    assert result.complete is False


def test_collect_429_on_page_two_keeps_page_one():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if "/pagina/2/" in url:
            return response(url, 429, "Too many requests")
        return response(url, 200, search_html([row("9501")], pages=[2, 3]))

    site = FakeSite(pages)
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert [item.source_id for item in result.listings] == ["9501"]
    assert "apartamentos: stopped on page 2" in result.note
    assert result.complete is False
    assert DUPLEX_URL not in site.page_calls()  # the block ends the whole site


def test_block_in_a_second_category_stops_every_later_category():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 403, "forbidden")
        return response(url, 200, search_html([title_row(1), row("9511")]))

    site = FakeSite(pages)
    result = ld.LeindeckerCollector().collect(
        site.client(), rent_search(property_types=("apartment", "house"))
    )
    assert [item.source_id for item in result.listings] == ["9511"]  # kept, not complete
    assert result.complete is False and "duplex: stopped on page 1" in result.note
    assert [category(u) for u in site.page_calls()] == ["apartamentos", "duplex"]


def test_each_category_is_complete_on_its_own_and_shared_listings_count_once():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        return response(url, 200, search_html([title_row(1), row("9521")]))  # both categories

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert result.complete, result.note
    assert [item.source_id for item in result.listings] == ["9521"]
    assert result.reported_total == 2  # the sum of the two categories' totals


def test_a_category_short_of_its_total_is_named_and_partial():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 200, search_html([title_row(0)]))
        return response(url, 200, search_html([title_row(3), row("9531")]))

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert result.complete is False
    assert result.note == "apartamentos: read 1 of 3 listings"


def test_empty_category_with_a_zero_total_is_complete():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 200, search_html([title_row(0)]))
        return response(url, 200, search_html([title_row(1), row("9541")]))

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert result.complete, result.note


def test_empty_category_without_a_total_names_the_category():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 200, "<html><body>novo layout</body></html>")
        return response(url, 200, search_html([title_row(1), row("9551")]))

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert result.complete is False
    assert "duplex: no listing and no total on the first page" in result.note


def test_collect_unsupported_mode_is_a_note_and_no_request():
    site = paged_site({1: [row("9601")]})
    result = ld.LeindeckerCollector().collect(site.client(), rent_search(mode="lease"))
    assert result.listings == []
    assert result.complete is False
    assert "only rent and buy searches" in result.note
    assert site.page_calls() == []


def test_collect_missing_location_is_a_note_not_an_error():
    site = paged_site({1: [row("9602")]})
    result = ld.LeindeckerCollector().collect(site.client(), rent_search(settings={}))
    assert result.listings == []
    assert result.complete is False
    assert "source_settings value 'location'" in result.note


# -- listing page ---------------------------------------------------------------


def test_listing_page_fields_and_description():
    page = ld.parse_listing_page(listing_html("9001"), "9001")
    assert page.removed is False
    assert page.site_features == ()
    assert page.page_code == "9001"
    assert page.description == "Apartamento claro com vista.\nSol da manhã & vista."
    assert page.listing == Listing(
        source="leindecker",
        source_id="9001",
        url=LISTING_URL.format(code="9001"),
        title="Apartamento para alugar com 70m², 2 dormitórios",
        rent=2249.0,
        area_m2=70.0,
        bedrooms=2,
        neighborhood="Bairro Exemplo",
        city="Cidade Exemplo",
    )


def test_other_json_ld_blocks_are_ignored():
    page = ld.parse_listing_page(listing_html("9001", with_other_blocks=True))
    assert page.listing.source_id == "9001"
    assert page.listing.neighborhood == "Bairro Exemplo"
    assert page.page_code == "9001"


def test_listing_page_without_a_real_estate_listing_raises():
    html = '<script type="application/ld+json">{"@type": "BreadcrumbList"}</script>'
    with pytest.raises(CollectorError):
        ld.parse_listing_page(html)


def test_listing_page_zero_price_is_not_informed():
    html = listing_html("9002").replace('"price": 2249', '"price": 0')
    page = ld.parse_listing_page(html, "9002")
    assert page.listing.rent is None
    assert page.listing.extra == {"zero_reported": ["rent"]}


# -- read -----------------------------------------------------------------------


def listing(code="9001") -> Listing:
    return Listing(
        source="leindecker",
        source_id=code,
        url=LISTING_URL.format(code=code),
    )


def read_site(status, body):
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        return response(url, status, body)

    return FakeSite(pages)


def test_read_200_parses_the_page():
    site = read_site(200, listing_html("9001"))
    page = ld.LeindeckerCollector().read(site.client(), listing("9001"))
    assert page.removed is False
    assert page.page_code == "9001"
    assert page.listing.rent == 2249.0


def test_read_404_with_not_found_text_is_removed():
    site = read_site(404, "<html><h1>Imóvel não encontrado</h1></html>")
    page = ld.LeindeckerCollector().read(site.client(), listing())
    assert page.removed is True
    assert page.listing is None


def test_read_bare_404_is_a_collector_error():
    site = read_site(404, "<html><h1>Page</h1></html>")
    with pytest.raises(CollectorError):
        ld.LeindeckerCollector().read(site.client(), listing())


# -- regressions from the stage 9 review ------------------------------------------


def title_row(total: int) -> str:
    """The search title as the site streams it: a div with the class
    titulo-busca-ld holding the h1."""
    heading = el("h1", {"children": f"{total} apartamentos para alugar em Cidade Exemplo"})
    return "31:" + json.dumps(el("div", {"className": "titulo-busca-ld", "children": [heading]}))


def test_a_search_with_no_result_is_a_total_of_zero():
    heading = el("h1", {"children": "Não encontramos duplex para alugar em Cidade Exemplo"})
    box = el("div", {"className": "titulo-busca-ld", "children": [heading]})
    page = search_html(["31:" + json.dumps(box)])
    assert ld.parse_search_page(page) == ([], None, [], 0)


def test_the_total_in_the_title_makes_a_run_complete():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 200, search_html([title_row(0)]))
        return response(url, 200, search_html([title_row(2), row("9501"), row("9502")]))

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert result.reported_total == 2 and result.complete, result.note


def test_card_parts_streamed_as_separate_rows_are_put_back():
    card = article("9601", price="R$ 2.100", area=64, bedrooms=2, parking=None)
    infos = card[3]["children"][1]
    body = infos[3]["children"][1]  # the <a> holding itens-card and valores-card
    sizes, values = body[3]["children"]
    body[3]["children"] = ["$L35", "$L36"]
    rows = [
        "32:" + json.dumps(el("li", {"children": card}, "9601")),
        "35:" + json.dumps(sizes),
        "36:" + json.dumps(values),
    ]
    (listing,), _, problems, _total = ld.parse_search_page(search_html(rows))
    assert (listing.rent, listing.area_m2, listing.bedrooms) == (2100, 64, 2) and not problems


def test_a_page_without_cards_or_total_says_the_layout_may_have_changed():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        return response(url, 200, "<html><body><p>novo layout</p></body></html>")

    result = ld.LeindeckerCollector().collect(FakeSite(pages).client(), rent_search())
    assert not result.complete and "layout may have changed" in result.note


def test_huge_numbers_on_the_listing_page_are_a_collector_error():
    page = listing_html("9001").replace('"price": 2249', '"price": ' + "9" * 400)
    with pytest.raises(ld.CollectorError):
        ld.parse_listing_page(page, "9001")


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_error_on_the_listing_page_is_not_a_removal(status):
    from househunter.models import Listing

    listing = Listing(source="leindecker", source_id="9001", url=LISTING_URL.format(code="9001"))

    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        return response(url, status, "erro")

    with pytest.raises(ld.CollectorError):
        ld.LeindeckerCollector().read(FakeSite(pages).client(), listing)


def test_overlapping_pages_do_not_stop_the_reading():
    # Page 2 only repeats page 1 (the site's order shifts), page 3 has new ones.
    site = paged_site(
        {1: [row("9701"), row("9702")], 2: [row("9702"), row("9701")], 3: [row("9703")]},
        last=3,
    )
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert [item.source_id for item in result.listings] == ["9701", "9702", "9703"]
    assert len(apartment_calls(site)) == 3


def test_without_a_last_page_link_only_the_first_page_is_read():
    site = paged_site({1: [row("9801")], 2: [row("9802")]})  # no pagination links
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert len(apartment_calls(site)) == 1 and not result.complete


def test_an_empty_page_before_the_last_is_noted():
    site = paged_site({1: [row("9901")], 3: [row("9903")]}, last=3)
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    assert "page 2 of 3 was empty" in result.note and not result.complete


def test_a_stray_page_link_does_not_drive_the_reading():
    html = search_html([title_row(2), row("9911"), row("9912")])
    html = html.replace("</body>", '<a href="/blog/pagina/90/">blog</a></body>')
    _, last, _, _ = ld.parse_search_page(html)
    assert last is None


def test_the_total_bounds_the_last_page():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) == "duplex":
            return response(url, 200, search_html([title_row(0)]))
        return response(
            url, 200, search_html([title_row(2), row("9921"), row("9922")], pages=(59,))
        )

    site = FakeSite(pages)
    result = ld.LeindeckerCollector().collect(site.client(), rent_search())
    # 2 listings fit one page (+1 for overlap): at most 2 pages, not 59.
    assert len(apartment_calls(site)) <= 2 and result.complete


# -- sale searches (buy mode) -------------------------------------------------------

BUY_BASE = (
    "https://www.leindecker.com.br/busca/finalidade/comprar/cidade/cidade-exemplo/categorias/"
)
SALE_URL = "https://www.leindecker.com.br/imovel/venda/apartamento-exemplo_{code}/"


def buy_search(**kw) -> Search:
    return rent_search(mode="buy", **kw)


def sale_row(code, **kw) -> str:
    """A card whose link is a sale listing."""
    card = article(code, href=SALE_URL.format(code=code), **kw)
    return "3e:" + json.dumps(el("li", {"children": card}, code))


def test_search_url_for_sale_uses_the_comprar_path():
    assert ld.search_url(buy_search(), 1, "apartamentos") == BUY_BASE + "apartamentos/"
    assert ld.search_url(buy_search(), 2, "duplex") == BUY_BASE + "duplex/pagina/2/"


def test_sale_cards_carry_their_price_as_sale_price():
    rows = [sale_row("9101", price="R$ 400.000")]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows), "buy")
    assert problems == []
    (item,) = listings
    assert item.url == SALE_URL.format(code="9101")
    assert item.sale_price == 400000.0 and item.rent is None
    assert item.extra == {}


def test_a_rent_listing_inside_a_sale_search_is_refused():
    rows = [row("9102"), sale_row("9103")]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows), "buy")
    assert [item.source_id for item in listings] == ["9103"]
    assert problems == [
        "skipped a result: CollectorError: result 9102 is a rent listing inside a buy search"
    ]


def test_a_sale_listing_inside_a_rent_search_is_refused():
    rows = [sale_row("9104")]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows), "rent")
    assert listings == []
    assert problems == [
        "skipped a result: CollectorError: result 9104 is a buy listing inside a rent search"
    ]


def test_a_card_whose_url_says_neither_kind_is_a_problem():
    href = "https://www.leindecker.com.br/imovel/outro/apartamento-exemplo_9105/"
    rows = [row("9105", href=href)]
    listings, _, problems, _total = ld.parse_search_page(search_html(rows), "buy")
    assert listings == []
    assert problems == [
        "skipped a result: CollectorError: result 9105 does not say whether it is for sale or rent"
    ]


def test_sale_search_reads_the_buy_path_and_refuses_rent_cards():
    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        if category(url) != "apartamentos":
            return response(url, 200, search_html([title_row(0)]))
        return response(url, 200, search_html([title_row(2), sale_row("9111"), row("9112")]))

    site = FakeSite(pages)
    result = ld.LeindeckerCollector().collect(site.client(), buy_search())
    assert [item.source_id for item in result.listings] == ["9111"]
    assert result.listings[0].sale_price == 2249.0 and result.listings[0].rent is None
    assert result.complete is False
    assert "result 9112 is a rent listing inside a buy search" in result.note
    assert "apartamentos: read 1 of 2 listings" in result.note
    assert all(url.startswith(BUY_BASE) for url in site.page_calls())


def test_search_url_narrowed_to_a_neighborhood():
    base = "https://www.leindecker.com.br/busca/finalidade/comprar/cidade/cidade-exemplo/"
    url = ld.search_url(buy_search(), 1, "apartamentos", "Vila D'Exemplo")
    assert url == base + "bairros/vila-d-exemplo/categorias/apartamentos/"
    url = ld.search_url(buy_search(), 2, "apartamentos", "Vila D'Exemplo")
    assert url == base + "bairros/vila-d-exemplo/categorias/apartamentos/pagina/2/"


def neighborhood_site(answers):
    """Answers by (neighborhood slug, category): rows, or a status other than 200.
    What is not listed is an empty search."""

    def pages(url):
        if url.endswith("/robots.txt"):
            return response(url, 404, "")
        place = url.split("/bairros/")[1].split("/")[0]
        answer = answers.get((place, category(url)), [title_row(0)])
        if isinstance(answer, int):
            return response(url, answer, "")
        return response(url, 200, search_html(answer))

    return FakeSite(pages)


def test_each_neighborhood_is_a_search_with_its_own_total():
    site = neighborhood_site(
        {
            ("bairro-exemplo", "apartamentos"): [title_row(1), sale_row("9121")],
            ("vila-exemplo", "apartamentos"): [title_row(3), sale_row("9122"), sale_row("9123")],
        }
    )
    search = buy_search(neighborhoods=("Bairro Exemplo", "Vila Exemplo"))
    result = ld.LeindeckerCollector().collect(site.client(), search)
    assert [item.source_id for item in result.listings] == ["9121", "9122", "9123"]
    assert len(site.page_calls()) == 4  # two categories in two neighborhoods
    assert result.reported_total == 4 and result.complete is False
    assert result.note == "apartamentos in Vila Exemplo: read 2 of 3 listings"


def test_a_block_in_one_neighborhood_stops_the_site():
    site = neighborhood_site(
        {
            ("bairro-exemplo", "apartamentos"): [title_row(1), sale_row("9121")],
            ("vila-exemplo", "apartamentos"): 429,
        }
    )
    search = buy_search(neighborhoods=("Bairro Exemplo", "Vila Exemplo", "Outra Vila"))
    result = ld.LeindeckerCollector().collect(site.client(), search)
    assert [item.source_id for item in result.listings] == ["9121"]
    assert len(site.page_calls()) == 2 and result.complete is False
    assert result.note.startswith("apartamentos in Vila Exemplo: stopped on page 1")


def test_sale_listing_page_fills_sale_price_and_never_rent():
    page = ld.parse_listing_page(listing_html("9001", kind="venda"), "9001")
    assert page.listing.sale_price == 2249.0 and page.listing.rent is None
    assert page.listing.url == SALE_URL.format(code="9001")
    assert page.page_code == "9001"


def test_sale_listing_read_keeps_the_price_as_sale():
    site = read_site(200, listing_html("9001", kind="venda"))
    sale = Listing(source="leindecker", source_id="9001", url=SALE_URL.format(code="9001"))
    page = ld.LeindeckerCollector().read(site.client(), sale)
    assert page.listing.sale_price == 2249.0 and page.listing.rent is None


def test_sale_listing_zero_price_is_not_informed():
    html = listing_html("9002", kind="venda").replace('"price": 2249', '"price": 0')
    page = ld.parse_listing_page(html, "9002")
    assert page.listing.sale_price is None and page.listing.rent is None
    assert page.listing.extra == {"zero_reported": ["sale_price"]}
