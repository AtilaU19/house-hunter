"""Assisted import of saved listing pages.

Every page here is invented: hosts are example domains, values are examples.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from househunter import importer as im
from househunter.cli import main
from househunter.config import load_config
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
HOST = "https://www.portalexemplo.example.org"
RENT_URL = HOST + "/imovel/aluguel-apartamento-2-quartos-bairro-exemplo-id-2833026968/"


def cfg(tmp_path, **changes):
    base = load_config(ROOT / "config" / "example.yaml")
    return replace(base, data_dir=tmp_path / "data", **changes)


def saved_page(
    url: str | None = RENT_URL,
    *,
    price=2100,
    description="Apartamento com 2 dormitórios, elevador. Fale com 51 99999-0000.",
    lat=-30.03,
    how="canonical",
    extra_ld: list | None = None,
) -> str:
    dwelling = {
        "@type": "Apartment",
        "name": "Apartamento exemplo",
        "description": description,
        "floorSize": {"@type": "QuantitativeValue", "value": 62, "unitCode": "MTK"},
        "numberOfBedrooms": 2,
        "numberOfBathroomsTotal": 1,
        "address": {
            "@type": "PostalAddress",
            "streetAddress": "Rua Exemplo, 10",
            "addressLocality": "Cidade",
        },
        "geo": {"@type": "GeoCoordinates", "latitude": lat, "longitude": -51.2},
        "image": ["https://img.example.org/1.jpg"],
    }
    graph = [{"@type": "RealEstateListing", "offers": {"@type": "Offer", "price": price}}, dwelling]
    graph += extra_ld or []
    head = ""
    if url and how == "canonical":
        head = f'<link rel="canonical" href="{url}">'
    elif url and how == "og":
        head = f'<meta property="og:url" content="{url}">'
    elif url and how == "saved":
        head = f"<!-- saved from url=({len(url):04d}){url} -->"
    ld = json.dumps({"@context": "https://schema.org", "@graph": graph})
    return (
        f'<html><head>{head}<script type="application/ld+json">{ld}</script></head>'
        "<body>texto</body></html>"
    )


# -- one page ---------------------------------------------------------------------


def test_saved_page_states_a_rental():
    listing, text = im.parse_saved_page(saved_page(), "rent")
    assert listing.source == "portalexemplo" and listing.source_id == "2833026968"
    assert listing.url == RENT_URL  # tracking parameters and fragments dropped
    assert listing.rent == 2100.0 and listing.sale_price is None
    assert listing.property_type == "apartment"
    assert (listing.area_m2, listing.bedrooms, listing.bathrooms) == (62.0, 2, 1)
    assert (listing.lat, listing.lon) == (-30.03, -51.2)
    assert listing.street == "Rua Exemplo, 10" and listing.neighborhood is None
    assert listing.condo_fee is None and listing.property_tax is None  # not stated
    assert listing.photo_url == "https://img.example.org/1.jpg"
    assert listing.extra == {"imported": True}
    assert text.startswith("Apartamento com 2 dormitórios")


@pytest.mark.parametrize("how", ["canonical", "og", "saved"])
def test_page_address_from_any_marker(how):
    listing, _ = im.parse_saved_page(saved_page(RENT_URL + "?utm=x#fotos", how=how), "rent")
    assert listing.url == RENT_URL


def test_price_counts_only_for_the_kind_the_page_states():
    sale = HOST + "/imovel/venda-apartamento-2-quartos-id-1234567/"
    listing, _ = im.parse_saved_page(saved_page(sale), "rent")
    assert listing.rent is None and listing.sale_price is None
    listing, _ = im.parse_saved_page(saved_page(sale), "buy")
    assert listing.sale_price == 2100.0
    unclear = HOST + "/imovel/apartamento-2-quartos-1234567/"
    listing, _ = im.parse_saved_page(saved_page(unclear), "rent")
    assert listing.rent is None and listing.extra["price_unclassified"] == 2100.0


def test_unknown_values_stay_unknown():
    listing, text = im.parse_saved_page(saved_page(price=None, description=None, lat=None), "rent")
    assert listing.rent is None and listing.lat is None and text is None
    page = (
        f'<html><head><link rel="canonical" href="{HOST}/x/apartamento-y">'
        '<meta property="og:description" content="Texto do anúncio"></head></html>'
    )
    listing, text = im.parse_saved_page(page, "rent")
    assert listing.area_m2 is None and listing.bedrooms is None
    assert listing.property_type == "apartment"  # the address says it
    assert len(listing.source_id) == 16 and text == "Texto do anúncio"


def test_page_without_address_is_refused():
    with pytest.raises(im.PageError, match="address"):
        im.parse_saved_page(saved_page(None), "rent")
    with pytest.raises(im.PageError):
        im.parse_saved_page(saved_page("ftp://x/y"), "rent")


def test_source_names_and_codes():
    assert im.source_name("https://www.zapimoveis.com.br/imovel/x") == "zapimoveis"
    assert im.source_name("https://m.portalexemplo.example.org/") == "portalexemplo"
    assert im.source_name("https://app.portalexemplo.com.br/x") == "portalexemplo"
    assert im.source_name("https://imoveis.portalexemplo.com.br/x") == "portalexemplo"
    with pytest.raises(im.PageError):
        im.source_name("https://192.0.2.1/imovel/1")
    assert im.source_id(HOST + "/propriedades/apto-2-quartos-2940133381.html") == "2940133381"
    assert im.source_id(HOST + "/imovel/x/id-123456/") == "123456"
    assert im.source_id(HOST + "/imovel/apartamento-2-quartos-76.12m2-L2680") == "L2680"
    assert im.source_id(HOST + "/imovel/apartamento-para-alugar/23114-MF") == "23114"
    assert len(im.source_id(HOST + "/imovel/apartamento-exemplo")) == 16


def test_a_page_of_search_results_is_refused():
    results = {
        "@type": "ItemList",
        "itemListElement": [
            {"@type": "ListItem", "item": {"@type": "Product", "offers": {"price": p}}}
            for p in (2800, 3100)
        ],
    }
    with pytest.raises(im.PageError, match="search results"):
        im.parse_saved_page(saved_page(extra_ld=[results]), "rent")
    crumbs = {"@type": "BreadcrumbList", "itemListElement": [{"name": "a"}, {"name": "b"}]}
    assert im.parse_saved_page(saved_page(extra_ld=[crumbs]), "rent")[0].rent == 2100.0


# -- the step ---------------------------------------------------------------------


def write(folder: Path, name: str, body: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_import_records_listings_text_and_a_partial_run(tmp_path):
    pages = tmp_path / "salvos"
    write(pages, "a.html", saved_page())
    write(pages, "a_files/inner.html", saved_page(HOST + "/imovel/aluguel-id-7777777/"))
    write(pages, "b.htm", saved_page(HOST + "/imovel/aluguel-apartamento-id-5555555/", lat=-13.9))
    write(pages, "notes.txt", "not a page")
    write(pages, "c.html", "<html>sem endereço</html>")
    guarida = "https://www.guarida.com.br/imovel/alugar/x/123"
    write(pages, "d.html", saved_page(guarida))
    lines: list[str] = []
    config = cfg(tmp_path)
    with StateStore(tmp_path / "state.sqlite") as store:
        outcome = im.run_import(config, [pages], store=store, report=lines.append)
        assert outcome.imported == 2 and outcome.sources == {"portalexemplo": 2}
        assert len(outcome.skipped) == 2
        assert any("guarida.com.br has a collector" in s for s in outcome.skipped)
        key = "portalexemplo:2833026968"
        details = store.details(key)
        assert "99999-0000" not in details["description"]  # contacts masked
        assert details["features"]["elevator"] is True
        assert store.get("portalexemplo:5555555").lat is None  # outside the region
        (run,) = [r for r in store.runs() if r.source == "portalexemplo"]
        assert not run.complete and run.note == im.IMPORT_NOTE
        # Importing again updates the same listing; nothing is duplicated.
        im.run_import(config, [pages / "a.html"], store=store, report=lines.append)
        assert len(store.active("portalexemplo")) == 2
    assert lines[-1].startswith("imported 1 listing pages")


def test_import_refuses_a_page_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(im, "MAX_FILE_BYTES", 10)
    path = write(tmp_path, "a.html", saved_page())
    with StateStore(tmp_path / "state.sqlite") as store:
        outcome = im.run_import(cfg(tmp_path), [path], store=store, report=lambda _: None)
    assert outcome.imported == 0 and "larger than" in outcome.skipped[0]


def test_cli_import(tmp_path, capsys):
    import shutil

    import yaml

    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    data["data_dir"] = str(tmp_path / "data")
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "regions")
    config = tmp_path / "search.yaml"
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    page = write(tmp_path, "a.html", saved_page())
    assert main(["-c", str(config), "import", str(page)]) == 0
    assert "imported 1 listing pages (portalexemplo: 1)" in capsys.readouterr().out
    assert main(["-c", str(config), "import", str(tmp_path / "nada.html")]) == 1
    empty = write(tmp_path, "b.html", "<html></html>")
    assert main(["-c", str(config), "import", str(empty)]) == 1


# -- pages that state more than their own listing ---------------------------------


def test_a_second_listing_on_the_page_makes_its_values_unknown():
    other = {
        "@type": "Apartment",
        "numberOfBedrooms": 3,
        "offers": {"@type": "Offer", "price": 3500},
    }
    listing, text = im.parse_saved_page(saved_page(extra_ld=[other]), "rent")
    assert listing.bedrooms is None and listing.rent is None  # whose is which: unknown
    assert listing.area_m2 is None  # stated by one of two: whose?
    assert listing.street is None and text is None
    assert "numberOfBedrooms" in listing.extra["ambiguous"]
    assert "price" in listing.extra["ambiguous"]


def test_the_agency_data_is_not_the_listing():
    agency = {
        "@type": "RealEstateAgent",
        "name": "Imobiliária Exemplo",
        "address": {"@type": "PostalAddress", "streetAddress": "Avenida da Agência, 1"},
        "geo": {"@type": "GeoCoordinates", "latitude": -30.1, "longitude": -51.1},
    }
    page = saved_page(lat=None, extra_ld=[agency])
    listing, _ = im.parse_saved_page(page, "rent")
    assert listing.street == "Rua Exemplo, 10" and listing.lat is None
    seller = {"@type": "Product", "seller": agency, "offers": {"@type": "Offer", "price": 2100}}
    listing, _ = im.parse_saved_page(saved_page(lat=None, extra_ld=[seller]), "rent")
    assert listing.lat is None and listing.rent == 2100.0 and "ambiguous" not in listing.extra


def test_a_home_page_is_not_a_listing():
    with pytest.raises(im.PageError, match="home page"):
        im.parse_saved_page(saved_page(HOST + "/"), "rent")


def test_deeply_nested_json_does_not_stop_the_page():
    deep = '<script type="application/ld+json">' + "[" * 100_000 + "]" * 100_000 + "</script>"
    page = saved_page().replace("</head>", deep + "</head>")
    assert im.parse_saved_page(page, "rent")[0].rent == 2100.0


def test_words_for_rent_and_sale():
    lease = HOST + "/imovel/apartamento-for-lease-id-1234567/"
    assert im.parse_saved_page(saved_page(lease), "rent")[0].rent == 2100.0
    sell = HOST + "/imovel/apartamento-to-sell-id-1234567/"
    assert im.parse_saved_page(saved_page(sell), "buy")[0].sale_price == 2100.0


def test_declared_character_set_is_used(tmp_path):
    page = saved_page(description="Sacada e área de serviço").replace(
        "<head>", '<head><meta charset="iso-8859-1">'
    )
    path = tmp_path / "a.html"
    path.write_bytes(page.encode("iso-8859-1"))
    text = im.parse_saved_page(im.read_page(path), "rent")[1]
    assert text == "Sacada e área de serviço"


def test_import_refuses_collected_hosts_repeats_and_other_files(tmp_path):
    pages = tmp_path / "salvos_files"  # the folder named here is searched anyway
    write(pages, "a.html", saved_page())
    write(pages, "a2.html", saved_page(RENT_URL + "?utm=y"))
    write(pages, "b.html", saved_page("https://auxiliadorapredial.com.br/imovel/aluguel/987654"))
    write(pages, "c.html", saved_page("https://maffer.com.br/imovel/apartamento-1/1234-MF"))
    other = write(tmp_path, "notes.pdf", "not a page")
    with StateStore(tmp_path / "state.sqlite") as store:
        outcome = im.run_import(cfg(tmp_path), [pages, other], store=store, report=lambda _: None)
    assert outcome.imported == 1
    skipped = "\n".join(outcome.skipped)
    assert "same listing address as" in skipped and "a.html" in skipped
    assert "auxiliadorapredial.com.br has a collector" in skipped
    assert "maffer.com.br has a collector" in skipped
    assert "not a saved page" in skipped


def test_a_code_in_the_query_names_the_listing():
    one, _ = im.parse_saved_page(saved_page(HOST + "/imovel?id=1234&utm_source=x"), "rent")
    two, _ = im.parse_saved_page(saved_page(HOST + "/imovel?id=1235"), "rent")
    assert one.url == HOST + "/imovel?id=1234" and one.source_id == "1234"
    assert one.key != two.key


def test_the_agency_under_any_key_is_not_the_listing():
    agency = {
        "@type": "RealEstateAgent",
        "address": {"@type": "PostalAddress", "streetAddress": "Avenida da Agência, 1"},
        "geo": {"@type": "GeoCoordinates", "latitude": -30.1, "longitude": -51.1},
    }
    home = {"@type": "Apartment", "numberOfBedrooms": 2, "agent": agency, "contributor": agency}
    ld = json.dumps({"@context": "https://schema.org", "@graph": [home]})
    page = (
        f'<html><head><link rel="canonical" href="{RENT_URL}">'
        f'<script type="application/ld+json">{ld}</script></head></html>'
    )
    listing, _ = im.parse_saved_page(page, "rent")
    assert listing.street is None and listing.lat is None and listing.bedrooms == 2


def test_text_of_another_listing_is_not_borrowed():
    other = {
        "@type": "Product",
        "description": "Texto de outro imóvel",
        "offers": {"@type": "Offer", "price": 3500},
    }
    listing, text = im.parse_saved_page(saved_page(description=None, extra_ld=[other]), "rent")
    assert text is None and listing.rent is None  # the prices show a second listing
    assert "description" in listing.extra["ambiguous"]
    assert listing.photo_url == "https://img.example.org/1.jpg"  # the dwelling's own


def test_area_in_another_unit_and_entities_once():
    page = saved_page(description="Sol &amp;amp; vista").replace(
        '"unitCode": "MTK"', '"unitCode": "FTK"'
    )
    listing, text = im.parse_saved_page(page, "rent")
    assert listing.area_m2 is None and listing.extra["area_unit"] == "FTK"
    assert text == "Sol &amp; vista"


def test_price_of_the_other_kind_is_kept_aside():
    sale = HOST + "/imovel/venda-apartamento-id-1234567/"
    listing, _ = im.parse_saved_page(saved_page(sale), "rent")
    assert listing.rent is None and listing.extra["price_other_kind"] == {"buy": 2100.0}


def test_an_ip_address_is_not_a_site():
    for url in ("https://192.0.2.1/imovel/1", "https://[2001:db8::1]/imovel/123456"):
        with pytest.raises(im.PageError):
            im.source_name(url)
