"""The prices step, the sales reference in the score and the mode of a database.

Invented sales (no city data): a fake client writes the files, nothing is
downloaded. Hand-computed: each sale is 100 m², so a unit price u gives a price
of 100 * u. Five sales in Auxiliadora at 6000, 7000, 8000, 9000, 10000 R$/m²:
median 8000, inclusive quartiles 7000 and 9000.
"""

from __future__ import annotations

import io
import os
import zipfile
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from househunter.collect import run_collection
from househunter.config import load_config
from househunter.http import FetchError, PoliteClient
from househunter.importer import run_import
from househunter.layers import LayerError
from househunter.models import Listing
from househunter.places import layers_dir
from househunter.price_step import local_file, run_prices
from househunter.rank import rank, run_score
from househunter.read import run_read
from househunter.sheet import run_sheet
from househunter.state import StateError, StateStore

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 28)
HEADER = (
    "base_de_calculo;area_constr_privativa;bairro;data_pagamento;perc_transmitido;"
    "finalidade_construcao;ano_construcao"
)
URL_2025 = (
    "https://dadosabertos.poa.br/dataset/dd8ee5be-06f4-4107-a3bf-5e15aebba6c1/resource/"
    "e46f56f3-ac8a-4513-b155-5d3038a275b2/download/itbi-2025.zip"
)
URL_2026 = (
    "https://dadosabertos.poa.br/dataset/dd8ee5be-06f4-4107-a3bf-5e15aebba6c1/resource/"
    "b4cf6e78-6cb9-41f7-8ef7-57dc67feda0c/download/itbi-2026.zip"
)


def sale_row(unit: float, bairro: str = "Auxiliadora", when: str = "2026-06-01") -> str:
    return f"{unit * 100:.0f};100;{bairro};{when};100;APARTAMENTO;2000"


def csv_text(*rows: str) -> str:
    return "\n".join([HEADER, *rows]) + "\n"


def zip_of(text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("itbi.csv", text)
    return buffer.getvalue()


FIVE = [sale_row(u) for u in (6000, 7000, 8000, 9000, 10000)]


class FakeClient:
    """Serves the files by URL, records the requests; no network."""

    def __init__(self, files: dict[str, bytes], fail: set[str] | None = None):
        self.files = files
        self.fail = fail or set()
        self.calls: list[str] = []

    def download(self, url, dest, **_):
        self.calls.append(url)
        if url in self.fail:
            raise FetchError("the site did not answer")
        dest.write_bytes(self.files[url])
        return dest


def buy_cfg(tmp_path: Path, *, files=(URL_2025,)):
    base = load_config(ROOT / "config" / "example-buy.yaml")
    sales = replace(base.region.sales, files=tuple(files))
    return replace(
        base,
        region=replace(base.region, sales=sales),
        data_dir=tmp_path / "data",
        layers_dir=tmp_path / "layers",
    )


def set_age(path: Path, days: int) -> None:
    """Make the file's date `days` before TODAY, at noon local time (the step compares dates)."""
    moment = datetime(TODAY.year, TODAY.month, TODAY.day, 12) - timedelta(days=days)
    stamp = moment.timestamp()
    os.utime(path, (stamp, stamp))


def refs(store: StateStore) -> dict:
    return store.price_references()


# --- the prices step -------------------------------------------------------------


def test_listings_source_needs_no_download(tmp_path):
    cfg = load_config(ROOT / "config" / "example.yaml")
    client = FakeClient({})
    lines: list[str] = []
    outcome = run_prices(cfg, client=client, report=lines.append, today=TODAY)
    assert client.calls == []
    assert outcome.source == "listings"
    assert "nothing to download" in lines[0]


def test_sales_files_are_downloaded_once_and_give_the_reference(tmp_path):
    cfg = buy_cfg(tmp_path, files=(URL_2025, URL_2026))
    client = FakeClient(
        {URL_2025: zip_of(csv_text(*FIVE[:3])), URL_2026: zip_of(csv_text(*FIVE[3:]))}
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        outcome = run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        assert outcome.downloaded == 2 and outcome.neighborhoods == 1
        assert local_file(cfg, URL_2025).name == "porto_alegre-sales-itbi-2025.zip"
        assert local_file(cfg, URL_2025).parent == layers_dir(cfg) == tmp_path / "layers"
        ref = refs(store)["auxiliadora"]
        assert (ref["price_per_m2"], ref["samples"], ref["low"], ref["high"]) == (
            8000.0,
            5,
            7000.0,
            9000.0,
        )
        # Files younger than 30 days are not requested again.
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
    assert len(client.calls) == 2


def test_a_file_older_than_30_days_is_downloaded_again_and_replaces_the_old(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    with StateStore(tmp_path / "s.sqlite") as store:
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        target = local_file(cfg, URL_2025)
        set_age(target, 31)  # 31 days is older than 30
        client.files[URL_2025] = zip_of(
            csv_text(*[sale_row(u * 1.5) for u in (6000, 7000, 8000, 9000, 10000)])
        )
        lines: list[str] = []
        outcome = run_prices(cfg, client=client, store=store, report=lines.append, today=TODAY)
        assert outcome.refreshed == 1 and outcome.kept == 0
        assert refs(store)["auxiliadora"]["price_per_m2"] == pytest.approx(12000.0)
        assert not target.with_name(f"{target.stem}.new{target.suffix}").exists()


def test_exactly_30_days_is_still_current(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    with StateStore(tmp_path / "s.sqlite") as store:
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        set_age(local_file(cfg, URL_2025), 30)
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
    assert len(client.calls) == 1


def test_a_failed_refresh_keeps_the_old_file_and_says_so(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    with StateStore(tmp_path / "s.sqlite") as store:
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        target = local_file(cfg, URL_2025)
        before = target.read_bytes()
        set_age(target, 40)
        # The new copy is not a readable file: the old one must stay.
        client.files[URL_2025] = b"<html>the site sent a page instead of a file</html>"
        lines: list[str] = []
        outcome = run_prices(cfg, client=client, store=store, report=lines.append, today=TODAY)
        assert outcome.kept == 1 and outcome.refreshed == 0
        assert target.read_bytes() == before
        assert refs(store)["auxiliadora"]["price_per_m2"] == 8000.0  # still the old reference
    assert any("keeping the previous copy" in line for line in lines)
    assert not target.with_name(f"{target.stem}.new{target.suffix}").exists()


def test_a_refresh_that_cannot_connect_keeps_the_old_file(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    with StateStore(tmp_path / "s.sqlite") as store:
        run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        target = local_file(cfg, URL_2025)
        before = target.read_bytes()
        set_age(target, 45)
        client.fail.add(URL_2025)
        outcome = run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        assert outcome.kept == 1
        assert target.read_bytes() == before


def test_a_new_download_that_is_not_readable_is_deleted_and_the_state_untouched(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: b"not a zip at all"})
    with StateStore(tmp_path / "s.sqlite") as store:
        with pytest.raises(LayerError):
            run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        assert not local_file(cfg, URL_2025).exists()
        assert refs(store) == {}


def test_a_zip_without_its_csv_is_refused_as_a_layer_error(tmp_path):
    cfg = buy_cfg(tmp_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("leiame.txt", "sem tabela")
    client = FakeClient({URL_2025: buffer.getvalue()})
    with StateStore(tmp_path / "s.sqlite") as store:
        with pytest.raises(LayerError, match="exactly one .csv"):
            run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)


def test_references_below_the_minimum_sales_are_absent(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE[:4]))})  # four sales: none enough
    with StateStore(tmp_path / "s.sqlite") as store:
        outcome = run_prices(cfg, client=client, store=store, report=lambda _: None, today=TODAY)
        assert outcome.neighborhoods == 0 and refs(store) == {}


# --- the sales reference in the score -----------------------------------------------


def seed_buy(store: StateStore, sale_price: float, neighborhood: str = "Auxiliadora"):
    listing = Listing(
        source="guarida",
        source_id="1",
        url="https://guarida.example.org/1",
        sale_price=sale_price,
        area_m2=60,
        bedrooms=2,
        bathrooms=1,
        parking_spaces=1,
        condo_fee=300,
        property_type="apartment",
        lat=-30.03,
        lon=-51.22,
        street="Rua Exemplo",
        number="10",
    )
    run = store.start_run("guarida")
    store.record(run, listing)
    store.finish_run(run, complete=False)
    store.save_location(listing.key, listing.lat, listing.lon, neighborhood)
    store.save_flood(listing.key, {"observed_2024": 1000.0, "simulation_5_3m": 1000.0})
    return listing


def test_buy_score_uses_the_sales_reference_matched_by_name(tmp_path):
    cfg = buy_cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        store.replace_price_references(
            [
                {
                    "neighborhood_key": "auxiliadora",
                    "name": "Auxiliadora",
                    "price_per_m2": 8000.0,
                    "samples": 5,
                    "low": 7000.0,
                    "high": 9000.0,
                }
            ]
        )
        seed_buy(store, sale_price=360000.0, neighborhood="AUXILIADORA")  # 6000 R$/m²
        ranked, _ = rank(cfg, store)
    (only,) = ranked
    assert only.result.price_per_m2 == 6000.0
    assert only.result.reference_per_m2 == 8000.0
    assert only.result.discount == 25.0


def test_a_neighborhood_without_a_sales_reference_is_to_confirm(tmp_path):
    cfg = buy_cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed_buy(store, sale_price=360000.0)
        (only,) = rank(cfg, store)[0]
    assert only.result.discount is None
    assert "price per m2" in only.result.to_confirm


# --- sheet columns -------------------------------------------------------------------


def test_sheet_shows_the_price_columns_after_area_and_old_results_as_n_i(tmp_path):
    from househunter.xlsx import read_xlsx

    cfg = replace(
        buy_cfg(tmp_path),
        output=replace(
            buy_cfg(tmp_path).output, xlsx_path=str(tmp_path / "out.xlsx"), language="en", tab="Buy"
        ),
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        store.replace_price_references(
            [
                {
                    "neighborhood_key": "auxiliadora",
                    "name": "Auxiliadora",
                    "price_per_m2": 8000.0,
                    "samples": 5,
                    "low": 7000.0,
                    "high": 9000.0,
                }
            ]
        )
        seed_buy(store, sale_price=360000.0)
        score_now(cfg, store)
        run_sheet(cfg, store=store, report=lambda _: None)
        table = read_xlsx(tmp_path / "out.xlsx", "Buy")
        header = table[0]
        at = header.index("Area (m²)")
        assert header[at + 1 : at + 4] == ["Price per m²", "Reference per m²", "Discount (%)"]
        row = table[1]
        assert row[at + 1 : at + 4] == [6000, 8000, 25]
        # A result stored before the price columns existed still renders.
        store.replace_results(
            [
                {
                    "group_id": "guarida:1",
                    "key": "guarida:1",
                    "position": 1,
                    "members": ["guarida:1"],
                    "building": "guarida:1",
                    "capped": False,
                    "result": {
                        "passes": True,
                        "failures": [],
                        "to_confirm": [],
                        "score": 10.0,
                        "components": {},
                        "tier": "P1",
                        "monthly_total": None,
                        "total_complete": False,
                        "access_km": {},
                    },
                }
            ]
        )
        run_sheet(cfg, store=store, report=lambda _: None)
        table = read_xlsx(tmp_path / "out.xlsx", "Buy")
        assert table[1][at + 1 : at + 4] == ["N/I", "N/I", "N/I"]


def score_now(cfg, store):
    run_score(cfg, store=store, report=lambda _: None)


# --- one search mode per database ----------------------------------------------------


def refusing_client() -> PoliteClient:
    def refuse(*args, **kwargs):
        raise AssertionError("no request expected: the mode is refused first")

    return PoliteClient(
        delay_seconds=2, max_requests_per_host=1, transport=refuse, downloader=refuse
    )


def test_a_collection_refuses_another_mode_before_any_request(tmp_path):
    cfg = buy_cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        store.claim_mode("rent")
        with pytest.raises(StateError, match="holds a rent search"):
            run_collection(cfg, client=refusing_client(), store=store, report=lambda _: None)


def test_an_import_refuses_another_mode(tmp_path):
    cfg = buy_cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        store.claim_mode("rent")
        with pytest.raises(StateError, match="use another data_dir for a buy search"):
            run_import(cfg, [], store=store, report=lambda _: None)


def test_a_neighborhood_of_the_search_without_a_reference_is_reported(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    lines: list[str] = []
    with StateStore(tmp_path / "s.sqlite") as store:
        run_prices(cfg, client=client, store=store, report=lines.append, today=TODAY)
    (line,) = [text for text in lines if text.startswith("no sales reference for")]
    named = line.split(":")[0]
    assert "Independência" in named and "Auxiliadora" not in named


def test_the_later_steps_refuse_a_database_of_another_mode(tmp_path):
    cfg = buy_cfg(tmp_path)
    client = FakeClient({URL_2025: zip_of(csv_text(*FIVE))})
    with StateStore(tmp_path / "s.sqlite") as store:
        store.claim_mode("rent")
        for step in (
            lambda: run_prices(cfg, client=client, store=store, report=str, today=TODAY),
            lambda: run_read(cfg, client=client, store=store, report=str),
            lambda: run_score(cfg, store=store, report=str),
            lambda: run_sheet(cfg, store=store, report=str),
        ):
            with pytest.raises(StateError, match="holds a rent search"):
                step()
