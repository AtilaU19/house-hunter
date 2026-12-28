"""Stage 3: listing pages, details in the state and the reading step.

Pages are invented and reproduce only the structure of the real ones.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from househunter.collectors import auxiliadora as aux
from househunter.collectors.base import CollectorError
from househunter.config import load_config
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing
from househunter.read import current, outside_filters, run_read
from househunter.state import SCHEMA_VERSION, StateStore

ROOT = Path(__file__).resolve().parents[1]
BBOX = (-30.27, -51.31, -29.93, -51.01)  # the example region
ROBOTS = b"User-agent: *\nAllow: /\n"


class Clock:
    def __init__(self, start=datetime(2026, 12, 1, 12, tzinfo=timezone.utc)):
        self.t = start

    def __call__(self):
        self.t += timedelta(seconds=1)
        return self.t


def cfg():
    return load_config(ROOT / "config" / "example.yaml")


def ad(source="guarida", source_id="1", **kw) -> Listing:
    base = dict(
        source=source,
        source_id=source_id,
        url=f"https://{source}.example.org/imovel/{source_id}",
        rent=1500,
        bedrooms=2,
        property_type="apartment",
    )
    base.update(kw)
    return Listing(**base)


def seed(store: StateStore, *listings: Listing) -> None:
    by_source: dict[str, list[Listing]] = {}
    for listing in listings:
        by_source.setdefault(listing.source, []).append(listing)
    for source, items in by_source.items():
        run = store.start_run(source)
        for listing in items:
            store.record(run, listing)
        store.finish_run(run, complete=False)


# -- state: schema 2 ---------------------------------------------------------------


def test_schema_1_database_is_upgraded_in_place(tmp_path):
    path = tmp_path / "state.sqlite"
    with StateStore(path, now=Clock()) as store:
        seed(store, ad())
    db = sqlite3.connect(path)
    for table in (
        "details",
        "groups",
        "locations",
        "flood",
        "results",
        "price_references",
        "transit",
    ):
        db.execute(f"DROP TABLE {table}")
    db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with StateStore(path, now=Clock()) as store:
        assert store.get("guarida:1") is not None  # data kept
        store.save_details(
            "guarida:1",
            removed=False,
            description="x",
            site_features=[],
            features={},
            page_listing=None,
        )
    db = sqlite3.connect(path)
    version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    db.close()
    assert version == str(SCHEMA_VERSION)


def test_details_round_trip_and_removed_marks_gone(tmp_path):
    with StateStore(tmp_path / "s.sqlite", now=Clock()) as store:
        seed(store, ad(source_id="1"), ad(source_id="2"))
        page = ad(source_id="1", rent=1400)
        store.save_details(
            "guarida:1",
            removed=False,
            description="Texto",
            site_features=["elevador"],
            features={"elevator": True},
            page_listing=page,
        )
        details = store.details("guarida:1")
        assert details["description"] == "Texto" and details["features"] == {"elevator": True}
        assert details["page_listing"] == page and details["removed"] is False
        store.save_details(
            "guarida:2",
            removed=True,
            description=None,
            site_features=[],
            features={},
            page_listing=None,
        )
        assert store.status("guarida:2") == "gone"
        assert store.details("nowhere") is None


def test_unknown_listing_details_are_refused(tmp_path):
    with StateStore(tmp_path / "s.sqlite", now=Clock()) as store:
        with pytest.raises(Exception, match="no listing"):
            store.save_details(
                "guarida:9",
                removed=False,
                description=None,
                site_features=[],
                features={},
                page_listing=None,
            )


def test_keys_to_read_new_first_then_outdated(tmp_path):
    clock = Clock()
    with StateStore(tmp_path / "s.sqlite", now=clock) as store:
        seed(store, ad(source_id="1"), ad(source_id="2"), ad(source_id="3"))
        for key in ("guarida:1", "guarida:2"):
            store.save_details(
                key,
                removed=False,
                description=None,
                site_features=[],
                features={},
                page_listing=None,
            )
        recent = (clock.t - timedelta(minutes=5)).isoformat(timespec="seconds")
        assert store.keys_to_read("guarida", recent) == ["guarida:3"]
        later = (clock.t + timedelta(days=1)).isoformat(timespec="seconds")
        assert store.keys_to_read("guarida", later) == ["guarida:3", "guarida:1", "guarida:2"]


# -- selection and merging ---------------------------------------------------------------


@pytest.mark.parametrize(
    "change, reason",
    [
        (dict(bedrooms=1), "bedrooms"),
        (dict(property_type="house"), "property type"),
        (dict(rent=9000), "rent above the budget"),
        # Coordinates outside the region are a site's default point, not a fact:
        # they never rule a listing out (they are treated as unknown).
        (dict(lat=-23.5, lon=-46.6), None),
        (dict(bedrooms=None, rent=None, property_type=None), None),  # unknown never rules out
        (dict(), None),
    ],
)
def test_outside_filters(change, reason):
    assert outside_filters(replace(ad(), **change), cfg()) == reason


def test_current_fills_gaps_from_the_page_but_search_values_win():
    listing = ad(rent=1500, condo_fee=None, area_m2=60)
    page = ad(rent=1400, condo_fee=300, area_m2=None, parking_spaces=1)
    merged = current(listing, {"page_listing": page, "removed": False}, BBOX)
    # The search price is newer (read on every collection): it wins.
    assert (merged.rent, merged.condo_fee, merged.area_m2, merged.parking_spaces) == (
        1500,
        300,
        60,
        1,
    )
    assert current(listing, None, BBOX) == listing
    assert current(listing, {"page_listing": page, "removed": True}, BBOX) == listing


def test_reappeared_listing_is_read_again(tmp_path):
    clock = Clock()
    with StateStore(tmp_path / "s.sqlite", now=clock) as store:
        seed(store, ad(source_id="1"))
        store.save_details(
            "guarida:1",
            removed=True,
            description=None,
            site_features=[],
            features={},
            page_listing=None,
        )
        assert store.status("guarida:1") == "gone"
        seed(store, ad(source_id="1"))  # seen again in the search results
        assert store.status("guarida:1") == "active"
        recent = (clock.t - timedelta(minutes=5)).isoformat(timespec="seconds")
        assert store.keys_to_read("guarida", recent) == ["guarida:1"]


# -- Auxiliadora listing page --------------------------------------------------------------


def aux_listing_html(code="230", description_ref=True, other_first=False) -> str:
    listing = {
        "codigo": code,
        "link": f"https://www.auxiliadorapredial.com.br/imovel/aluguel/{code}/exemplo",
        "categoria": {"slug": "apartamento"},
        "valores": {"valor": 2000, "valorCondominio": 500, "valorIptu": 80},
        "dormitorios": "2",
        "banheiros": 1,
        "vagas": "1",
        "areaPrivativa": 70,
        "endereco": {
            "bairro": {"nome": "Bairro Exemplo"},
            "cidade": {"nome": "Cidade Exemplo"},
            "tipoEndereco": "Rua",
            "logradouro": "Exemplo",
            "numero": "5",
        },
        "coordenadas": "-30.05,-51.15",
        "descricao": "$2c" if description_ref else "Texto direto.",
        "caracteristicaImovel": [
            {"slug": "areaPrivativa", "valor": "70"},
            {"slug": "dormitorios", "valor": "2"},
            {"slug": "area-de-servico", "valor": None},
        ],
        "caracteristicaCondominio": [{"slug": "elevador"}, {"slug": "salao-de-festas"}],
        "campanhas": [{"slug": "mobiliado"}, {"slug": "agendamento-digital"}],
        "agencia": {"nome": "Agência Exemplo", "email": "agencia@example.org"},
        "corretor": {"nome": "Pessoa Exemplo", "telefone": "00 0000-0000"},
    }
    other = dict(listing, codigo="999", descricao="Outro anúncio", link="https://x.example.org/999")
    building = {
        "codigo": "17",
        "descricao": "Descrição do prédio, não do anúncio.",
        "caracteristicas": [],
    }
    text = "Alugue sem fiador.\n\nApartamento com sacada e elevador. Área: 70 m²."
    rows = [
        "0:" + json.dumps({"x": 1}),
        "5:" + json.dumps(["$", "div", None, {"empreendimento": building}]),
    ]
    rows.append("6:" + json.dumps(["$", "div", None, {"imovel": other}]) if other_first else "")
    rows.append("7:" + json.dumps(["$", "div", None, {"imovel": listing}]))
    stream = "\n".join(r for r in rows if r) + "\n"
    stream += f"2c:T{len(text.encode()):x},{text}"
    middle = len(stream) // 3
    chunks = [stream[:middle], stream[middle:]]
    return "".join(f"<script>self.__next_f.push([1,{json.dumps(c)}])</script>" for c in chunks)


def test_auxiliadora_listing_page_fields_features_and_text():
    page = aux.parse_listing_page(aux_listing_html(), "230")
    assert (
        page.description == "Alugue sem fiador.\n\nApartamento com sacada e elevador. Área: 70 m²."
    )
    assert page.site_features == ("area-de-servico", "elevador", "salao-de-festas", "mobiliado")
    assert page.listing.key == "auxiliadora:230" and page.listing.condo_fee == 500
    dumped = json.dumps(page.listing.to_dict(), ensure_ascii=False) + repr(page)
    for private in ("Agência Exemplo", "agencia@example.org", "Pessoa Exemplo", "0000-0000"):
        assert private not in dumped


def test_auxiliadora_listing_page_picks_the_listing_by_code():
    page = aux.parse_listing_page(aux_listing_html(other_first=True), "230")
    assert page.listing.key == "auxiliadora:230"
    with pytest.raises(CollectorError):
        aux.parse_listing_page(aux_listing_html(), "404")
    assert aux.parse_listing_page(aux_listing_html(description_ref=False)).description == (
        "Texto direto."
    )


def test_auxiliadora_listing_page_without_data_is_a_layout_problem():
    with pytest.raises(CollectorError):
        aux.parse_listing_page("<html>nothing</html>", "230")


# -- reading step end to end ------------------------------------------------------------------


class FakeWeb:
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []
        self.t = 0.0

    def transport(self, url, headers, timeout, max_bytes):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, ROBOTS)
        return self.pages(url)

    def client(self, **kw):
        def sleep(seconds):
            self.t += seconds

        options = dict(
            delay_seconds=2,
            max_requests_per_host=100,
            transport=self.transport,
            clock=lambda: self.t,
            sleep=sleep,
            now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
        )
        options.update(kw)
        return PoliteClient(**options)


def html(body: str) -> RawResponse:
    return RawResponse(200, "", {"content-type": "text/html; charset=utf-8"}, body.encode())


def test_follow_redirects_false_returns_the_redirect():
    web = FakeWeb(lambda url: RawResponse(302, url, {"location": "/imovel/nao-encontrado"}, b""))
    response = web.client().get("https://a.example.org/imovel/1", follow_redirects=False)
    assert response.status == 302 and response.headers["location"] == "/imovel/nao-encontrado"
    assert len(web.calls) == 2  # robots.txt and the page; the target is not fetched


def test_auxiliadora_removed_redirect_is_recognized_without_fetching_it():
    web = FakeWeb(lambda url: RawResponse(302, url, {"location": "/imovel/nao-encontrado"}, b""))
    listing = ad(source="auxiliadora", source_id="230")
    listing = replace(listing, url="https://www.auxiliadorapredial.com.br/imovel/aluguel/230")
    page = aux.AuxiliadoraCollector().read(web.client(), listing)
    assert page.removed
    assert not any("nao-encontrado" in c for c in web.calls)


def guarida_listing_html(code: str, removed=False) -> str:
    imovel = (
        None
        if removed
        else {
            "codigo": code,
            "url": f"/imovel/alugar/bairro-exemplo/apartamento/{code}",
            "tipo": {"slug": "apartamento"},
            "descricao": "Apartamento de 2 dormitórios, 3º andar, com elevador e portaria 24h.",
            "logradouro": "Rua Exemplo, 10",
            "latitude": "-30.03",
            "longitude": "-51.20",
            "breadcrumbs": [
                {"tipo": "cidade", "nome": "Cidade Exemplo"},
                {"tipo": "bairro", "nome": "Bairro Exemplo"},
            ],
            "valores": {"valor": "R$ 1.450", "condominio": "R$ 300"},
            "propriedades": [{"slug": "dormitorios", "valor": "2"}],
            "caracteristicas": {"imovel": ["sacada"], "condominio": ["elevador"]},
        }
    )
    data = {"props": {"pageProps": {"imovel": imovel}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def guarida_listing(code: str, **kw) -> Listing:
    return ad(
        source="guarida",
        source_id=code,
        url=f"https://guarida.com.br/imovel/alugar/bairro-exemplo/apartamento/{code}",
        **kw,
    )


def test_run_read_reads_filters_and_records(tmp_path):
    def pages(url):
        code = url.rsplit("/", 1)[1]
        return html(guarida_listing_html(code, removed=(code == "3")))

    web = FakeWeb(pages)
    config = cfg()
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            guarida_listing("1"),
            guarida_listing("2", bedrooms=1),  # outside the filters: never requested
            guarida_listing("3"),
        )
        lines: list[str] = []
        (outcome, *_) = run_read(
            config, sources=["guarida"], client=web.client(), store=store, report=lines.append
        )
        assert (outcome.read, outcome.removed, outcome.filtered) == (1, 1, 1)
        assert not any(c.endswith("/2") for c in web.calls)
        details = store.details("guarida:1")
        assert details["features"]["elevator"] is True
        assert details["page_listing"].rent == 1450
        assert store.status("guarida:3") == "gone"
        # Read again only after refresh_days.
        again = run_read(
            config, sources=["guarida"], client=web.client(), store=store, report=lines.append
        )
        assert again[0].read == 0
        later = datetime.now(timezone.utc) + timedelta(days=31)
        again = run_read(
            config,
            sources=["guarida"],
            client=web.client(),
            store=store,
            now=lambda: later,
            report=lines.append,
        )
        assert again[0].read == 1


def test_run_read_stops_a_site_at_the_first_block(tmp_path):
    web = FakeWeb(lambda url: RawResponse(429, url, {}, b""))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"), guarida_listing("2"), guarida_listing("3"))
        (outcome, *_) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
    assert outcome.stopped and outcome.left == 3 and outcome.read == 0
    assert len([c for c in web.calls if "robots" not in c]) == 1


def test_run_read_errors_in_a_row_stop_the_site(tmp_path):
    web = FakeWeb(lambda url: html("<html>changed layout</html>"))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, *(guarida_listing(str(i)) for i in range(8)))
        (outcome, *_) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
    assert outcome.errors == 5 and "errors in a row" in outcome.stopped and outcome.left == 3


def test_run_read_refuses_a_page_showing_another_listing(tmp_path):
    web = FakeWeb(lambda url: html(guarida_listing_html("777")))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"))
        (outcome,) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
        assert outcome.errors == 1 and outcome.read == 0
        assert store.details("guarida:1") is None  # nothing from listing 777 is recorded


def test_run_read_survives_a_page_that_breaks_the_parser(tmp_path):
    deep = '<script id="__NEXT_DATA__">' + "[" * 100_000 + "</script>"
    web = FakeWeb(lambda url: html(deep))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"))
        (outcome,) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
    assert outcome.errors == 1


def test_disallowed_listing_is_skipped_not_the_whole_site(tmp_path):
    robots = b"User-agent: *\nDisallow: /privado/\n"

    def transport(url, headers, timeout, max_bytes):
        web.calls.append(url)
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, robots)
        if url.endswith("/1"):
            return RawResponse(301, url, {"location": "/privado/x"}, b"")
        return html(guarida_listing_html(url.rsplit("/", 1)[1]))

    web = FakeWeb(lambda url: None)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"), guarida_listing("2"))
        (outcome,) = run_read(
            cfg(),
            sources=["guarida"],
            client=web.client(transport=transport),
            store=store,
            report=lambda _: None,
        )
    assert outcome.errors == 1 and outcome.read == 1 and not outcome.stopped
    assert not any("/privado/" in c for c in web.calls)


def test_auxiliadora_ordinary_redirect_costs_one_extra_request():
    def pages(url):
        if url.endswith("/antigo/230"):
            return RawResponse(301, url, {"location": "/imovel/aluguel/230/novo"}, b"")
        return html(aux_listing_html())

    web = FakeWeb(pages)
    listing = replace(
        ad(source="auxiliadora", source_id="230"),
        url="https://www.auxiliadorapredial.com.br/antigo/230",
    )
    page = aux.AuxiliadoraCollector().read(web.client(), listing)
    assert page.page_code == "230"
    assert [c for c in web.calls if "robots" not in c] == [
        "https://www.auxiliadorapredial.com.br/antigo/230",
        "https://www.auxiliadorapredial.com.br/imovel/aluguel/230/novo",
    ]


# -- regressions from the stage 3 review (removal, contacts, stream rows) -----------


def guarida_not_found_html() -> str:
    data = {"props": {"pageProps": {"imovel": None, "naoEncontrado": True}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def test_guarida_404_is_removed_only_with_the_sites_not_found_page():
    listing = guarida_listing("1")
    web = FakeWeb(lambda url: RawResponse(404, url, {}, guarida_not_found_html().encode()))
    from househunter.collectors import guarida as gu

    assert gu.GuaridaCollector().read(web.client(), listing).removed
    bare = FakeWeb(lambda url: RawResponse(404, url, {}, b"<html>Not Found</html>"))
    with pytest.raises(CollectorError):
        gu.GuaridaCollector().read(bare.client(), listing)


def test_auxiliadora_404_is_removed_only_with_the_sites_not_found_page():
    listing = replace(
        ad(source="auxiliadora", source_id="230"),
        url="https://www.auxiliadorapredial.com.br/imovel/aluguel/230",
    )
    page = "<html><h1>Imóvel não encontrado</h1></html>".encode()
    web = FakeWeb(lambda url: RawResponse(404, url, {}, page))
    assert aux.AuxiliadoraCollector().read(web.client(), listing).removed
    bare = FakeWeb(lambda url: RawResponse(404, url, {}, b"<html>error</html>"))
    with pytest.raises(CollectorError):
        aux.AuxiliadoraCollector().read(bare.client(), listing)


def test_layout_change_never_marks_listings_gone(tmp_path):
    data = {"props": {"pageProps": {"listing": {}}}}
    body = f'<script id="__NEXT_DATA__">{json.dumps(data)}</script>'
    web = FakeWeb(lambda url: html(body))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"), guarida_listing("2"))
        (outcome,) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
        assert outcome.removed == 0 and outcome.errors == 2
        assert store.count("gone") == 0


def test_contacts_in_the_text_are_masked_before_storing(tmp_path):
    def pages(url):
        body = guarida_listing_html("1").replace(
            "portaria 24h.", "portaria 24h. Fale com (51) 99999-0000 ou corretor@example.org."
        )
        return html(body)

    web = FakeWeb(pages)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, guarida_listing("1"))
        run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
        text = store.details("guarida:1")["description"]
    assert "99999-0000" not in text and "corretor@example.org" not in text
    assert "[contact removed]" in text and "portaria 24h" in text


def test_auxiliadora_text_row_in_the_middle_of_the_stream():
    text = "Área: 70 m² com sacada.\nSegunda linha."
    stream = (
        '7:["$","div",null,'
        + json.dumps(
            {
                "imovel": {
                    "codigo": "230",
                    "link": "https://x.example.org/230",
                    "descricao": "$2c",
                    "caracteristicaImovel": [],
                }
            }
        )
        + "]\n"
        + f"2c:T{len(text.encode()):x},{text}"
        + '9:["$","p",null,{}]\n'
    )
    page_html = f"<script>self.__next_f.push([1,{json.dumps(stream)}])</script>"
    assert aux.parse_listing_page(page_html, "230").description == text


def test_auxiliadora_object_without_link_is_not_the_listing():
    stream = (
        '5:["$","div",null,'
        + json.dumps({"x": {"codigo": "230", "descricao": "prédio", "caracteristicaImovel": []}})
        + "]\n"
    )
    page_html = f"<script>self.__next_f.push([1,{json.dumps(stream)}])</script>"
    with pytest.raises(CollectorError):
        aux.parse_listing_page(page_html, "230")


def test_within_region_and_current_drop_a_default_point():
    from househunter.read import OUTSIDE_KEY, within_region

    bbox = cfg().region.bbox
    far = ad(lat=-13.901082, lon=-50.713422)
    cleaned = within_region(far, bbox)
    assert cleaned.lat is None and cleaned.lon is None
    assert cleaned.extra[OUTSIDE_KEY] == [-13.901082, -50.713422]
    assert within_region(ad(lat=-30.03, lon=-51.22), bbox).lat == -30.03
    # A page with a good point fills the gap left by the search's default point.
    page = ad(lat=-30.04, lon=-51.20)
    merged = current(far, {"page_listing": page, "removed": False}, bbox)
    assert (merged.lat, merged.lon) == (-30.04, -51.20)
    # A point exactly on the region's edge is inside; swapped lat/lon is outside.
    south, west, north, east = bbox
    assert within_region(ad(lat=south, lon=west), bbox).lat == south
    assert within_region(ad(lat=-51.2, lon=-30.03), bbox).lat is None


def test_a_page_never_adds_the_other_kind_of_price():
    sale = Listing(source="x", source_id="1", url="https://example.org/1", sale_price=400000.0)
    page = Listing(source="x", source_id="1", url="https://example.org/1", rent=400000.0)
    merged = current(sale, {"page_listing": page, "removed": False}, BBOX)
    assert merged.rent is None and merged.sale_price == 400000.0
    merged = current(page, {"page_listing": sale, "removed": False}, BBOX)
    assert merged.sale_price is None and merged.rent == 400000.0
