"""Stage 5: the locate and flood steps with invented layers.

Builders come from the layer tests: a zipped shapefile in a local Transverse
Mercator projection and a GeoPackage with two flood layers.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_layers import _gpkg_blob, _make_gpkg, _ring, _wkb_polygon
from test_shapefile import LAT0, LON0, _projected_neighborhoods, _zip

from househunter import places
from househunter.config import FloodMap, load_config
from househunter.http import PoliteClient, RawResponse
from househunter.layers import LayerError, LayerIndex, list_layers
from househunter.models import Listing
from househunter.places import (
    display_name,
    flood_file,
    name_key,
    neighborhoods_file,
    read_neighborhoods,
    run_flood,
    run_locate,
)
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]


def config(tmp_path):
    return replace(load_config(ROOT / "config" / "example.yaml"), data_dir=tmp_path / "data")


def flood_gpkg(path):
    # Observed flood: a square 0.01° east of the neighborhoods; simulation: farther east.
    observed = _gpkg_blob(4326, _wkb_polygon([_ring(LON0 + 0.05, LAT0, 0.01)]))
    simulated = _gpkg_blob(4326, _wkb_polygon([_ring(LON0 + 0.08, LAT0, 0.01)]))
    _make_gpkg(
        path,
        {
            "analise_ada_inundacao_20240506": (4326, [("a", observed)]),
            "poa_inundacao_2024_530cm": (4326, [("s", simulated)]),
        },
    )


def listing(sid, lat=None, lon=None):
    return Listing(
        source="guarida",
        source_id=sid,
        url=f"https://guarida.com.br/imovel/{sid}",
        lat=lat,
        lon=lon,
        neighborhood="Bairro do Anúncio",
    )


def seed(store, *listings):
    run = store.start_run("guarida")
    for x in listings:
        store.record(run, x)
    store.finish_run(run, complete=False)


def no_network():
    def refuse(*args, **kwargs):
        raise AssertionError("no request expected: the layer is already downloaded")

    return PoliteClient(
        delay_seconds=2, max_requests_per_host=1, transport=refuse, downloader=refuse
    )


def test_names():
    assert display_name("VILA  ASSUNÇÃO") == "Vila Assunção"
    assert display_name("PASSO DA AREIA") == "Passo da Areia"
    assert name_key("CEL. APARICIO BORGES") == name_key("Coronel Aparício Borges")
    assert name_key("Jardim  Botânico") == name_key("JARDIM BOTANICO")


def test_locate_uses_the_official_polygon_not_the_listing_text(tmp_path):
    cfg = config(tmp_path)
    target = neighborhoods_file(cfg)
    target.parent.mkdir(parents=True)
    shutil.copy(_zip(tmp_path, _projected_neighborhoods()), target)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            listing("1", LAT0 + 0.0005, LON0 + 0.0005),  # inside Bairro Exemplo
            listing("2", LAT0 + 0.0015, LON0 + 0.0015),  # inside the hole
            listing("3", LAT0 + 0.001, LON0 + 0.021),  # Centro Exemplo, second record
            listing("4"),  # no coordinates
        )
        lines = []
        outcome = run_locate(cfg, client=no_network(), store=store, report=lines.append)
        assert (outcome.located, outcome.outside, outcome.without_coordinates) == (2, 1, 1)
        assert store.location("guarida:1")["neighborhood"] == "Bairro Exemplo"
        assert store.location("guarida:2")["neighborhood"] is None
        assert store.location("guarida:3")["neighborhood"] == "Centro Exemplo"
        assert store.location("guarida:4")["lat"] is None
        # Configured names that are not official are reported, not guessed.
        assert "Cidade Baixa" in outcome.unknown_config_names
        assert "not an official neighborhood name" in lines[0]


def test_locate_downloads_the_layer_once_through_the_polite_client(tmp_path):
    cfg = config(tmp_path)
    source = _zip(tmp_path, _projected_neighborhoods())
    calls = []

    def transport(url, headers, timeout, max_bytes):
        calls.append(url)
        return RawResponse(200, url, {}, b"User-agent: *\nAllow: /\n")

    def downloader(url, headers, timeout, dest, max_bytes):
        calls.append(url)
        dest.write_bytes(source.read_bytes())
        return RawResponse(200, url, {"content-type": "application/zip"}, b"")

    t = [0.0]
    client = PoliteClient(
        delay_seconds=2,
        max_requests_per_host=10,
        transport=transport,
        downloader=downloader,
        clock=lambda: t[0],
        sleep=lambda s: t.__setitem__(0, t[0] + s),
        now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", LAT0 + 0.0005, LON0 + 0.0005))
        run_locate(cfg, client=client, store=store, report=lambda _: None)
        run_locate(cfg, client=client, store=store, report=lambda _: None)
    assert [c for c in calls if not c.endswith("robots.txt")] == [cfg.region.neighborhoods["url"]]


def test_flood_distances_and_unknown_without_coordinates(tmp_path):
    cfg = config(tmp_path)
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    flood_gpkg(target)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            listing("1", LAT0, LON0 + 0.045),  # 0.005° west of the observed square
            listing("2", LAT0 + 0.005, LON0 + 0.055),  # inside the observed square
            listing("3"),
        )
        outcome = run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        assert (outcome.measured, outcome.without_coordinates) == (2, 1)
        near = store.flood("guarida:1")
        assert near["observed_2024"] == pytest.approx(482, rel=0.02)  # 0.005° of longitude
        assert near["simulation_5_3m"] > near["observed_2024"]
        assert store.flood("guarida:2")["observed_2024"] == 0.0
        assert store.flood("guarida:3") == {}  # unknown, not "far"


def test_the_flood_file_keeps_the_maps_of_the_region_and_drops_the_rest(tmp_path):
    cfg = replace(config(tmp_path), flood_maps={"simulation_5_3m": FloodMap(150)})
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    square = _gpkg_blob(4326, _wkb_polygon([_ring(LON0 + 0.05, LAT0, 0.01)]))
    used = ["analise_ada_inundacao_20240506", "poa_inundacao_2024_530cm"]
    _make_gpkg(target, {name: (4326, [("a", square)]) for name in (*used, "abrigos")})
    said = []
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", LAT0, LON0 + 0.045))
        run_flood(cfg, client=no_network(), store=store, report=said.append)
        # The map that this search did not choose stays for another one.
        assert list_layers(target) == used
        assert "kept only the flood maps" in said[0]
        said.clear()
        outcome = run_flood(cfg, client=no_network(), store=store, report=said.append)
        assert outcome.known == 1 and len(said) == 1


def test_a_flood_file_that_cannot_be_made_smaller_is_used_whole(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    flood_gpkg(target)

    def full_disk(*args):
        raise OSError("no space left")

    monkeypatch.setattr(places, "keep_layers", full_disk)
    said = []
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", LAT0 + 0.005, LON0 + 0.055))
        run_flood(cfg, client=no_network(), store=store, report=said.append)
        assert store.flood("guarida:1")["observed_2024"] == 0.0
    assert "stays whole: no space left" in said[0]


def test_only_the_chosen_flood_maps_are_measured(tmp_path):
    cfg = replace(config(tmp_path), flood_maps={"simulation_5_3m": FloodMap(150)})
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    flood_gpkg(target)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", LAT0, LON0 + 0.045))
        store.save_flood("guarida:1", {"observed_2024": 5.0})  # of an earlier choice
        run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        assert set(store.flood("guarida:1")) == {"simulation_5_3m"}
        assert store.flood_layers() == {"simulation_5_3m"}


def test_flood_beyond_the_measured_range_is_none(tmp_path):
    cfg = config(tmp_path)
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    flood_gpkg(target)
    with StateStore(tmp_path / "s.sqlite") as store:
        # Inside the region (its southwest corner) and more than 20 km from both layers.
        seed(store, listing("1", -30.26, -51.30))
        run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        assert store.flood("guarida:1") == {"observed_2024": None, "simulation_5_3m": None}


def test_a_flood_layer_without_polygons_is_an_error_not_far(tmp_path):

    cfg = config(tmp_path)
    target = flood_file(cfg)
    target.parent.mkdir(parents=True)
    observed = _gpkg_blob(4326, _wkb_polygon([_ring(LON0 + 0.05, LAT0, 0.01)]))
    _make_gpkg(
        target,
        {
            "analise_ada_inundacao_20240506": (4326, [("a", observed)]),
            "poa_inundacao_2024_530cm": (4326, []),  # empty
        },
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", LAT0, LON0))
        with pytest.raises(LayerError, match="no polygons"):
            run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        assert store.flood("guarida:1") == {}


def test_a_bad_download_is_deleted_and_a_bad_file_says_how_to_refresh(tmp_path):

    cfg = config(tmp_path)

    def transport(url, headers, timeout, max_bytes):
        return RawResponse(200, url, {}, b"User-agent: *\nAllow: /\n")

    def downloader(url, headers, timeout, dest, max_bytes):
        dest.write_bytes(b"not a zip at all")
        return RawResponse(200, url, {"content-type": "application/zip"}, b"")

    t = [0.0]
    client = PoliteClient(
        delay_seconds=2,
        max_requests_per_host=10,
        transport=transport,
        downloader=downloader,
        clock=lambda: t[0],
        sleep=lambda s: t.__setitem__(0, t[0] + s),
        now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        with pytest.raises(LayerError, match="not a usable layer"):
            run_locate(cfg, client=client, store=store, report=lambda _: None)
        assert not neighborhoods_file(cfg).exists()
        neighborhoods_file(cfg).write_bytes(b"also not a zip")
        with pytest.raises(LayerError, match="delete"):
            run_locate(cfg, client=no_network(), store=store, report=lambda _: None)


# -- coordinates outside the region (a site's default point) ----------------------


def test_a_default_point_outside_the_region_is_unknown_not_far(tmp_path):
    cfg = config(tmp_path)
    for target, build in ((flood_file(cfg), flood_gpkg),):
        target.parent.mkdir(parents=True, exist_ok=True)
        build(target)
    shutil.copy(_zip(tmp_path, _projected_neighborhoods()), neighborhoods_file(cfg))
    with StateStore(tmp_path / "s.sqlite") as store:
        # Stored by an older version: the point a site uses for "no location".
        seed(store, listing("1", -13.901082, -50.713422))
        located = run_locate(cfg, client=no_network(), store=store, report=lambda _: None)
        flooded = run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        assert located.without_coordinates == 1 and located.outside == 0
        assert store.location("guarida:1")["lat"] is None
        assert flooded.without_coordinates == 1 and store.flood("guarida:1") == {}


def test_a_region_without_layers_still_records_the_coordinates(tmp_path):
    # Many cities publish neither layer: both steps say so and go on.
    cfg = config(tmp_path)
    region = replace(cfg.region, neighborhoods={}, flood_layers={}, flood_dataset={})
    cfg = replace(cfg, region=region, flood_enabled=False)
    said = []
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", -30.03, -51.22), listing("2"))
        outcome = run_locate(cfg, client=no_network(), store=store, report=said.append)
        flood = run_flood(cfg, client=no_network(), store=store, report=said.append)
        assert store.location("guarida:1")["neighborhood"] is None
        assert store.location("guarida:1")["lat"] == -30.03
        assert store.flood("guarida:1") == {}
    assert (outcome.located, outcome.without_coordinates, outcome.unknown_config_names) == (
        0,
        1,
        (),
    )
    assert flood.measured == 0
    assert "no neighborhood layer" in said[0] and "no flood layers" in said[-1]


def test_flood_disabled_measures_nothing(tmp_path):
    cfg = replace(config(tmp_path), flood_enabled=False)
    said = []
    with StateStore(tmp_path / "s.sqlite") as store:
        run_flood(cfg, client=no_network(), store=store, report=said.append)
    assert said == ["flood.enabled is false: flood distances not measured"]


def test_name_key_joins_spelling_variants_without_spaces():
    # Words are joined without spaces after abbreviation expansion, so every
    # spelling of one neighborhood is one key.
    assert name_key("Mont'Serrat") == name_key("Mont Serrat") == name_key("MONTSERRAT")
    assert name_key("Mont'Serrat") == "montserrat"
    assert name_key("CEL. APARICIO BORGES") == "coronelaparicioborges"
    assert name_key("Vila Ipanema") != name_key("Vila Ipiranga")


def test_a_file_of_a_whole_state_keeps_only_the_city_rows(tmp_path):
    path = _zip(tmp_path, _projected_neighborhoods())
    everything = read_neighborhoods(path, {"name_field": "NOME"})
    assert len(everything) > 1
    only = read_neighborhoods(path, {"name_field": "NOME", "where": {"NOME": "Centro Exemplo"}})
    assert only and {str(f.attributes["NOME"]) for f in only} == {"Centro Exemplo"}
    assert read_neighborhoods(path, {"name_field": "NOME", "where": {"NOME": "Other"}}) == []


def test_a_filter_on_a_missing_column_is_an_error(tmp_path):
    path = _zip(tmp_path, _projected_neighborhoods())
    with pytest.raises(LayerError, match="CD_MUN"):
        read_neighborhoods(path, {"name_field": "NOME", "where": {"CD_MUN": "1"}})


def test_locate_and_flood_measure_only_what_changed(tmp_path, monkeypatch):
    cfg = replace(config(tmp_path), flood_maps={"observed_2024": FloodMap(350)})
    names, floods = neighborhoods_file(cfg), flood_file(cfg)
    names.parent.mkdir(parents=True)
    shutil.copy(_zip(tmp_path, _projected_neighborhoods()), names)
    flood_gpkg(floods)
    searched, measured = [], []
    containing, nearest = LayerIndex.containing, LayerIndex.nearest_distance_m
    monkeypatch.setattr(LayerIndex, "containing", lambda *a: searched.append(1) or containing(*a))
    monkeypatch.setattr(
        LayerIndex, "nearest_distance_m", lambda *a: measured.append(1) or nearest(*a)
    )

    def flood(cfg):
        measured.clear()
        outcome = run_flood(cfg, client=no_network(), store=store, report=lambda _: None)
        return len(measured), outcome

    def observed():
        return store.flood("guarida:1")["observed_2024"]

    def run(cfg):
        searched.clear()
        outcome = run_locate(cfg, client=no_network(), store=store, report=lambda _: None)
        found, distances = len(searched), flood(cfg)[0]
        assert (outcome.located, outcome.outside) == (1, 1)
        return found, distances

    inside, moved = (LAT0 + 0.0005, LON0 + 0.0005), (LAT0 + 0.0004, LON0 + 0.0008)
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("1", *inside), listing("2", LAT0, LON0 + 0.03))
        assert run(cfg)[1] == 2
        before = observed()
        assert run(cfg) == (0, 0)
        assert "(2 already were)" in flood(cfg)[1].message()
        # A map chosen later is the only one measured, and the other keeps its answer.
        both = replace(
            cfg, flood_maps={"observed_2024": FloodMap(350), "simulation_5_3m": FloodMap(150)}
        )
        assert run(both) == (0, 2)
        assert observed() == before
        assert set(store.flood("guarida:1")) == {"observed_2024", "simulation_5_3m"}
        # A listing that moved is placed and measured again, alone; flood by itself
        # knows it too, there and back.
        seed(store, listing("1", *moved))
        assert flood(both)[0] == 2 and observed() != before
        seed(store, listing("1", *inside))
        assert flood(both)[0] == 2 and observed() == before
        seed(store, listing("1", *moved))
        assert run(both)[1] == 2
        seed(store, listing("1", *inside))
        run(both)
        # The region names another table for the same map: only that map is measured.
        tables = dict(cfg.region.flood_dataset["layers"])
        # The old table stays in use, so the file stays as it is.
        tables["flood_2015"] = tables["observed_2024"]
        tables["observed_2024"] = tables["simulation_5_3m"]
        dataset = {**cfg.region.flood_dataset, "layers": tables}
        other = replace(both, region=replace(cfg.region, flood_dataset=dataset))
        assert run(other) == (0, 2)
        assert observed() == store.flood("guarida:1")["simulation_5_3m"] != before
        # Another copy of a file counts even when its date is an old one.
        for path in (names, floods):
            os.utime(path, (1_500_000_000, 1_500_000_000))
        assert run(other)[1] == 4 and len(searched) > 0
