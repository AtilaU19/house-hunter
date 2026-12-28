"""The reading order of the read step (priority.py) and the all-steps order.

Listings and pages are invented; nothing here touches the network or data/.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from househunter import cli
from househunter.collectors.base import APPROXIMATE_KEY, UNCONFIRMED_KEY
from househunter.config import load_config
from househunter.http import PoliteClient, RawResponse
from househunter.models import Listing
from househunter.priority import reading_order
from househunter.rank import evaluation, known
from househunter.read import run_read
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
ROBOTS = b"User-agent: *\nAllow: /\n"
CENTER = (-30.03, -51.22)  # inside the example region, in P1 when located there


def cfg(**changes):
    return replace(load_config(ROOT / "config" / "example.yaml"), **changes)


def ad(source_id: str, **kw) -> Listing:
    base = dict(
        source="guarida",
        source_id=source_id,
        url=f"https://guarida.example.org/imovel/{source_id}",
        rent=1500,
        condo_fee=0.0,  # complete fees: the budget can be judged
        property_tax=0.0,
        other_fees=0.0,
        bedrooms=2,
        property_type="apartment",
        lat=CENTER[0],
        lon=CENTER[1],
    )
    base.update(kw)
    return Listing(**base)


def seed(store: StateStore, *listings: Listing) -> None:
    run = store.start_run("guarida")
    for listing in listings:
        store.record(run, listing)
    store.finish_run(run, complete=False)


def locate(store, key, neighborhood, observed=None):
    store.save_location(key, CENTER[0], CENTER[1], neighborhood)
    if observed is not None:
        store.save_flood(key, {"observed_2024": observed, "simulation_5_3m": 1000.0})


def read_page(store, key, **features):
    store.save_details(
        key,
        removed=False,
        description="Texto do anúncio.",
        site_features=[],
        features=features,
        page_listing=None,
    )


# -- order and exclusion -------------------------------------------------------------


def test_order_is_by_score_so_a_better_place_beats_a_higher_rent(tmp_path):
    # Both pass the budget; the first is in P1 (full neighborhood points), the second in P3.
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1", rent=1600), ad("2", rent=1400))
        locate(store, "guarida:1", "Cidade Baixa")
        locate(store, "guarida:2", "Centro Histórico")
        worth, excluded = reading_order(cfg(), store, ["guarida:2", "guarida:1"])
    assert worth == ["guarida:1", "guarida:2"] and excluded == []


def test_equal_scores_are_ordered_by_price_with_unknown_prices_last(tmp_path):
    only_neighborhood = {"neighborhood": 100.0}  # the rent cannot change the score
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1", rent=1600), ad("2", rent=1400), ad("3", rent=None))
        worth, _ = reading_order(
            cfg(weights=only_neighborhood), store, ["guarida:1", "guarida:2", "guarida:3"]
        )
    assert worth == ["guarida:2", "guarida:1", "guarida:3"]


def test_flooded_and_over_budget_listings_are_excluded_not_read(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            ad("1"),
            ad("2"),  # flooded: measured 100 m from the flood layer
            ad("3", rent=9000),  # over the budget
            ad("4", bedrooms=1),  # too few bedrooms
        )
        locate(store, "guarida:1", "Cidade Baixa", observed=1000.0)
        locate(store, "guarida:2", "Cidade Baixa", observed=100.0)
        worth, excluded = reading_order(
            cfg(), store, ["guarida:1", "guarida:2", "guarida:3", "guarida:4"]
        )
    assert worth == ["guarida:1"]
    assert sorted(excluded) == ["guarida:2", "guarida:3", "guarida:4"]


def test_an_old_page_that_breaks_a_filter_is_read_again_last(tmp_path):
    # What only the page said may have changed: it does not exclude for good.
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1", rent=1400), ad("2", rent=1900), ad("3", rent=9000))
        read_page(store, "guarida:1", bedrooms_stated=1)  # the text says one bedroom
        read_page(store, "guarida:2")
        read_page(store, "guarida:3")  # the search results themselves break the budget
        worth, excluded = reading_order(cfg(), store, ["guarida:1", "guarida:2", "guarida:3"])
    assert worth == ["guarida:2", "guarida:1"] and excluded == ["guarida:3"]


def test_a_point_the_page_calls_approximate_does_not_exclude(tmp_path):
    # The flood distance was measured at a point the page later said is only
    # the area: it says nothing about this listing.
    page = replace(ad("1", rent=9000), lat=None, lon=None, extra={APPROXIMATE_KEY: True})
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1", rent=None))
        locate(store, "guarida:1", "Cidade Baixa", observed=100.0)
        store.save_details(
            "guarida:1",
            removed=False,
            description="Texto do anúncio.",
            site_features=[],
            features={},
            page_listing=page,
        )
        worth, excluded = reading_order(cfg(), store, ["guarida:1"])
    assert worth == ["guarida:1"] and excluded == []


def test_a_point_the_page_may_still_call_approximate_does_not_exclude(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, replace(ad("1"), extra={UNCONFIRMED_KEY: True}), ad("2"))
        for key in ("guarida:1", "guarida:2"):
            locate(store, key, "Cidade Baixa", observed=100.0)  # near the flood
        worth, excluded = reading_order(cfg(), store, ["guarida:1", "guarida:2"])
    assert worth == ["guarida:1"] and excluded == ["guarida:2"]


def test_unknown_values_never_exclude(tmp_path):
    bare = Listing(source="guarida", source_id="1", url="https://guarida.example.org/1")
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, bare)
        # No location, no flood distance, no price, no page: steps not run yet.
        worth, excluded = reading_order(cfg(), store, ["guarida:1"])
    assert worth == ["guarida:1"] and excluded == []


def test_without_coordinates_the_stated_neighborhood_orders_but_never_excludes(tmp_path):
    def flat(source_id, neighborhood, **kw):
        return ad(source_id, neighborhood=neighborhood, lat=None, lon=None, **kw)

    c = cfg(excluded_neighborhoods=("Bairro Excluído",))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            flat("1", "bairro excluido", rent=1000),
            flat("2", "Centro Histórico", rent=1400),
            flat("3", "cidade baixa", rent=1600),
            flat("4", None, rent=1000),
        )
        keys = [f"guarida:{i}" for i in range(1, 5)]
        worth, excluded = reading_order(c, store, keys)
        # The score itself never takes the site's word for the neighborhood.
        results = [evaluation(c, store, known(c, store), key) for key in keys]
    assert excluded == []
    assert worth[0] == "guarida:3"  # the site says it is in the first tier
    assert worth[-1] == "guarida:1"  # likely excluded: after the unknown one
    assert all(r.passes and r.tier is None for r in results)
    assert all("neighborhood" in r.to_confirm for r in results)


def test_the_expected_discount_orders_listings_without_coordinates(tmp_path):
    c = load_config(ROOT / "config" / "example-buy.yaml")
    c = replace(c, price_reference=replace(c.price_reference, source="listings"))

    def home(source_id, price, area=70, **kw):
        return ad(
            source_id,
            rent=None,
            sale_price=price,
            area_m2=area,
            neighborhood="Auxiliadora",
            **kw,
        )

    with StateStore(tmp_path / "s.sqlite") as store:
        around = [home(str(i), 390000 + i) for i in range(10, 17)]
        dear = home("1", 380000, lat=None, lon=None)
        cheap = home("2", 400000, area=110, lat=None, lon=None)  # per m²
        seed(store, *around, dear, cheap)
        for listing in around:
            locate(store, listing.key, "Auxiliadora")
        worth, excluded = reading_order(c, store, [dear.key, cheap.key])
    assert worth == [cheap.key, dear.key] and excluded == []


def test_never_read_listings_come_before_stale_ones(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1", rent=1400), ad("2", rent=1900))
        locate(store, "guarida:1", "Cidade Baixa")  # the better one, but already read
        locate(store, "guarida:2", "Centro Histórico")
        read_page(store, "guarida:1")
        worth, _ = reading_order(cfg(), store, ["guarida:1", "guarida:2"])
    assert worth == ["guarida:2", "guarida:1"]


# -- the read step uses the order and the page limit ---------------------------------


class FakeWeb:
    def __init__(self, page):
        self.page = page
        self.calls: list[str] = []
        self.t = 0.0

    def transport(self, url, headers, timeout, max_bytes):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, ROBOTS)
        return self.page(url)

    def client(self):
        def sleep(seconds):
            self.t += seconds

        return PoliteClient(
            delay_seconds=2,
            max_requests_per_host=100,
            transport=self.transport,
            clock=lambda: self.t,
            sleep=sleep,
            now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
        )


def guarida_page(code: str) -> RawResponse:
    imovel = {
        "codigo": code,
        "url": f"/imovel/alugar/bairro-exemplo/apartamento/{code}",
        "tipo": {"slug": "apartamento"},
        "descricao": "Apartamento de 2 dormitórios, com elevador.",
        "valores": {"valor": "R$ 1.450", "condominio": "R$ 0"},
        "propriedades": [{"slug": "dormitorios", "valor": "2"}],
        "caracteristicas": {"imovel": [], "condominio": ["elevador"]},
    }
    data = {"props": {"pageProps": {"imovel": imovel}}}
    body = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    return RawResponse(200, "", {"content-type": "text/html"}, body.encode())


def test_flooded_listing_is_never_requested_and_counts_as_filtered(tmp_path):
    web = FakeWeb(lambda url: guarida_page(url.rsplit("/", 1)[1]))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, ad("1"), ad("2"))
        locate(store, "guarida:1", "Cidade Baixa", observed=1000.0)
        locate(store, "guarida:2", "Cidade Baixa", observed=100.0)
        (outcome,) = run_read(
            cfg(), sources=["guarida"], client=web.client(), store=store, report=lambda _: None
        )
    assert outcome.read == 1 and outcome.filtered == 1
    assert not any(c.endswith("/2") for c in web.calls)


def test_page_limit_stops_the_site_and_counts_what_is_left(tmp_path):
    web = FakeWeb(lambda url: guarida_page(url.rsplit("/", 1)[1]))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, *(ad(str(i)) for i in range(1, 6)))
        (outcome,) = run_read(
            cfg(read_max_pages_per_site=2),
            sources=["guarida"],
            client=web.client(),
            store=store,
            report=lambda _: None,
        )
    assert outcome.read == 2 and outcome.left == 3
    assert outcome.stopped == "page limit of 2 reached (read.max_pages_per_site)"
    assert len([c for c in web.calls if "robots" not in c]) == 2


def test_page_limit_counts_errors_too(tmp_path):
    web = FakeWeb(lambda url: RawResponse(200, url, {}, b"<html>changed layout</html>"))
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, *(ad(str(i)) for i in range(1, 6)))
        (outcome,) = run_read(
            cfg(read_max_pages_per_site=2),
            sources=["guarida"],
            client=web.client(),
            store=store,
            report=lambda _: None,
        )
    assert outcome.errors == 2 and outcome.read == 0
    assert outcome.stopped.startswith("page limit of 2 reached")
    assert outcome.left == 3


# -- the all command's step order ----------------------------------------------------


def record_steps(monkeypatch) -> list[str]:
    calls: list[str] = []

    def recorder(name):
        return lambda cfg, **kwargs: calls.append(name)

    names = {
        "run_collection": "collect",
        "run_read": "read",
        "run_dedup": "dedup",
        "run_locate": "locate",
        "run_flood": "flood",
        "run_prices": "prices",
        "run_transit": "transit",
        "run_score": "score",
        "run_sheet": "sheet",
    }
    for attr, name in names.items():
        monkeypatch.setattr(cli, attr, recorder(name))
    return calls


def test_all_runs_locate_and_flood_before_and_after_read(monkeypatch, capsys):
    calls = record_steps(monkeypatch)
    assert cli.main(["-c", str(ROOT / "config" / "example.yaml"), "all"]) == 0
    assert calls == [
        "collect",
        "locate",
        "flood",
        "prices",
        "transit",
        "read",
        "locate",
        "flood",
        "transit",
        "dedup",
        "score",
        "sheet",
    ]
    capsys.readouterr()


def test_all_without_the_sites_neither_collects_nor_reads(monkeypatch, capsys):
    calls = record_steps(monkeypatch)
    config = str(ROOT / "config" / "example.yaml")
    assert cli.main(["-c", config, "all", "--skip-sites"]) == 0
    assert calls == ["locate", "flood", "prices", "transit", "dedup", "score", "sheet"]


def test_all_says_which_step_it_is_on_and_a_single_step_does_not(monkeypatch, capsys):
    calls = record_steps(monkeypatch)
    config = str(ROOT / "config" / "example.yaml")
    assert cli.main(["-c", config, "all"]) == 0
    said = [line for line in capsys.readouterr().out.splitlines() if line.startswith("[")]
    assert said == [f"[{n}/{len(calls)}] {name}" for n, name in enumerate(calls, 1)]
    assert cli.main(["-c", config, "sheet"]) == 0
    assert "[" not in capsys.readouterr().out
