"""Guarida listing page (stage 3) against an invented page.

Every value is invented: no real address, listing code or agency appears here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from househunter.collectors import guarida as gu
from househunter.collectors.base import CollectorError


def listing_html(imovel: Any, **page_props: Any) -> str:
    """A page whose __NEXT_DATA__ holds ``imovel`` (None means "no listing")."""
    props = {"imovel": imovel, **page_props}
    data = {"props": {"pageProps": props}}
    return (
        '<html><body><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(data)
        + "</script></body></html>"
    )


def imovel(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "codigo": 9002,
        "url": "/imovel/alugar/bairro-exemplo-cidade-exemplo-rs/apartamento/9002",
        "titulo": "Apartamento para aluguel, 2 quartos, Bairro Exemplo - Cidade Exemplo/RS",
        "tipo": {"slug": "apartamento"},
        "negocio": "alugar",
        "finalidade": "residencial",
        "descricao": "Apartamento claro.\n\n  Sala   ampla,\tcom sacada.\nPrédio com portaria.",
        "descricaoHtml": "<p>Texto HTML</p>",
        "endereco": "Rua Exemplo, 100  - Outro Bairro - Outra Cidade - RS",
        "logradouro": "Rua Exemplo, 100 ",
        "latitude": "-30.0300000",
        "longitude": "-51.2000000",
        "breadcrumbs": [
            {"nome": "Aluguel", "tipo": "negocio"},
            {"nome": "RS", "tipo": "estado"},
            {"nome": "Cidade Exemplo", "tipo": "cidade"},
            {"nome": "Bairro Exemplo", "tipo": "bairro"},
        ],
        "valores": {
            "valor": "R$ 1.500",
            "condominio": "R$ 290",
            "iptu": "R$ 58",
            "seguroFogo": "R$ 375",
            "servico": "R$ 39",
            "total": "R$ 1.887",
        },
        "propriedades": [
            {"slug": "dormitorios", "valor": "2"},
            {"slug": "banheiro", "valor": "2"},
            {"slug": "area", "valor": "68"},
            {"slug": "vaga", "valor": "1"},
            {"slug": "suite", "valor": "1"},
        ],
        "caracteristicas": {
            "imovel": ["Patio", "pet", "sacada"],
            "condominio": ["elevador", "portaria-24h", "Pet"],
        },
        "fotos": [
            {"url": "https://example.org/foto-1.jpg"},
            {"url": "https://example.org/foto-2.jpg"},
        ],
        "similares": [{"codigo": 7777, "url": "/imovel/alugar/x/apartamento/7777"}],
    }
    base.update(over)
    return base


def test_full_page_fields_come_from_the_page():
    page = gu.parse_listing_page(listing_html(imovel()))
    listing = page.listing
    assert listing is not None
    assert page.removed is False
    assert listing.source == "guarida"
    assert listing.source_id == "9002"
    assert (
        listing.url
        == "https://guarida.com.br/imovel/alugar/bairro-exemplo-cidade-exemplo-rs/apartamento/9002"
    )
    assert listing.rent == 1500.0
    assert listing.condo_fee == 290.0
    assert listing.property_tax == 58.0
    # service fee 39 + the yearly fire insurance 375 / 12
    assert listing.other_fees == 70.25
    assert listing.bedrooms == 2
    assert listing.bathrooms == 2
    assert listing.area_m2 == 68.0
    assert listing.parking_spaces == 1
    assert listing.extra["suites"] == 1
    assert listing.extra["total_reported"] == 1887.0
    assert listing.extra["fire_insurance"] == 375.0
    assert listing.street == "Rua Exemplo"
    assert listing.number == "100"
    assert listing.lat == -30.03
    assert listing.lon == -51.2
    assert listing.photo_url == "https://example.org/foto-1.jpg"
    assert listing.property_type == "apartment"


def test_neighborhood_and_city_come_from_breadcrumbs_not_endereco():
    # The endereco names "Outro Bairro" and "Outra Cidade"; the breadcrumbs win.
    listing = gu.parse_listing_page(listing_html(imovel())).listing
    assert listing is not None
    assert listing.neighborhood == "Bairro Exemplo"
    assert listing.city == "Cidade Exemplo"


def test_missing_breadcrumbs_leave_place_empty():
    listing = gu.parse_listing_page(listing_html(imovel(breadcrumbs=None))).listing
    assert listing is not None
    assert listing.neighborhood is None
    assert listing.city is None


def test_description_keeps_paragraph_newlines_and_collapses_spaces():
    description = gu.parse_listing_page(listing_html(imovel())).description
    assert description == "Apartamento claro.\n\nSala ampla, com sacada.\nPrédio com portaria."


def test_features_from_both_lists_lower_cased_and_deduplicated():
    page = gu.parse_listing_page(listing_html(imovel()))
    assert page.site_features == ("patio", "pet", "sacada", "elevador", "portaria-24h")


def test_description_falls_back_to_html_without_tags():
    html_only = imovel(
        descricao=None,
        descricaoHtml="<p>Sala &amp; cozinha.</p><p>Vista<br>para a rua</p>",
    )
    description = gu.parse_listing_page(listing_html(html_only)).description
    assert description == "Sala & cozinha.\nVista\npara a rua"


def test_null_listing_is_removed():
    page = gu.parse_listing_page(listing_html(None))
    assert page.removed is True
    assert page.listing is None
    assert page.description is None
    assert page.site_features == ()


def test_missing_listing_key_is_a_changed_layout_not_a_removal():
    data = {"props": {"pageProps": {}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
    with pytest.raises(gu.CollectorError):
        gu.parse_listing_page(html)


def test_missing_next_data_is_a_changed_layout():
    with pytest.raises(CollectorError):
        gu.parse_listing_page("<html><body>nada aqui</body></html>")


def test_undecodable_next_data_is_a_changed_layout():
    html = '<script id="__NEXT_DATA__" type="application/json">{not json</script>'
    with pytest.raises(CollectorError):
        gu.parse_listing_page(html)


def test_page_without_props_is_a_changed_layout():
    html = '<script id="__NEXT_DATA__" type="application/json">{"other": 1}</script>'
    with pytest.raises(CollectorError):
        gu.parse_listing_page(html)


def test_similar_listings_are_ignored():
    page = gu.parse_listing_page(listing_html(imovel()))
    assert page.listing is not None
    assert page.listing.source_id != "7777"
    assert "7777" not in repr(page)


def test_malformed_fields_never_raise():
    odd = imovel(
        propriedades="2 quartos",
        breadcrumbs="Bairro Exemplo",
        valores="R$ 1500",
        caracteristicas=["pet"],
        descricao=["lista"],
        descricaoHtml=["lista"],
        fotos="foto",
    )
    page = gu.parse_listing_page(listing_html(odd))
    assert page.listing is not None
    assert page.listing.rent is None
    assert page.listing.bedrooms is None
    assert page.listing.neighborhood is None
    assert page.site_features == ()
    assert page.description is None


def test_breadcrumb_with_list_type_does_not_raise():
    odd = imovel(breadcrumbs=[{"nome": "X", "tipo": ["bairro"]}, "texto"])
    listing = gu.parse_listing_page(listing_html(odd)).listing
    assert listing is not None
    assert listing.neighborhood is None


def test_zero_condominium_is_not_informed_and_noted():
    odd = imovel(valores={"valor": "R$ 1.500", "condominio": "R$ 0"})
    listing = gu.parse_listing_page(listing_html(odd)).listing
    assert listing is not None
    assert listing.condo_fee is None
    assert listing.extra["zero_reported"] == ["condo_fee"]


def test_unbuildable_listing_keeps_description_and_features():
    page = gu.parse_listing_page(listing_html(imovel(codigo=None)))
    assert page.listing is None
    assert page.removed is False
    assert page.description is not None
    assert page.site_features == ("patio", "pet", "sacada", "elevador", "portaria-24h")
