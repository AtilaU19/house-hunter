"""The search file as a form: what the browser page reads and writes."""

from __future__ import annotations

import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from househunter.config import SCORE_CRITERIA, load_config, load_region
from househunter.searchform import (
    Conflict,
    FormError,
    create,
    form_of,
    new_form,
    points,
    search_files,
    update,
    version_of,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def folder(tmp_path):
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "config" / "regions")
    return tmp_path / "config"


@pytest.fixture
def region():
    return load_region(ROOT / "config" / "regions" / "porto_alegre.yaml", [])


def rent(region, **values):
    return {**new_form("rent", region, "en"), "max_monthly_total": 2000, **values}


def buy(region, **values):
    return {**new_form("buy", region, "en"), "max_price": 300000, **values}


def tier(label="P1", names=(), near=None, km=None, rest=False):
    return {
        "label": label,
        "neighborhoods": list(names),
        "near_place": near,
        "max_km": km,
        "rest": rest,
    }


def place(**values):
    return {
        "name": "Work",
        "lat": -30.03,
        "lon": -51.2,
        "max_straight_km": 2,
        "max_walk_to_stop_m": None,
        "max_transit_minutes": None,
        "required": True,
        **values,
    }


def problems(folder, region, form):
    with pytest.raises(FormError) as caught:
        create(folder, form, region, "en")
    assert not search_files(folder)  # nothing is written
    assert not list(folder.glob(".search.*"))
    return {(p["field"], p["key"]) for p in caught.value.problems}


@pytest.mark.parametrize("name", ["example.yaml", "example-buy.yaml"])
def test_saving_an_unchanged_form_keeps_the_whole_search(folder, region, name):
    path = folder / "local.yaml"
    shutil.copy(ROOT / "config" / name, path)
    before = load_config(path)
    update(path, form_of(before), region, "en", version=version_of(path))
    assert load_config(path) == before


@pytest.mark.parametrize("mode", ["rent", "buy"])
def test_a_new_search_has_a_file_and_a_data_folder_of_its_own(folder, region, mode):
    form = rent(region) if mode == "rent" else buy(region)
    form["name"] = "Perto do Trabalho!"
    first, second = (create(folder, form, region, "pt-BR") for _ in range(2))
    assert [first.name, second.name] == [
        "local-perto-do-trabalho.yaml",
        "local-perto-do-trabalho-2.yaml",
    ]
    one, two = load_config(first), load_config(second)
    assert one.mode == mode and one.data_dir != two.data_dir
    assert one.output.xlsx_path != two.output.xlsx_path
    assert one.layers_dir == two.layers_dir  # the 220 MB file is shared
    assert sum(one.weights.values()) == 100
    assert list(search_files(folder)) == ["local-perto-do-trabalho-2", "local-perto-do-trabalho"]


def test_a_data_folder_left_by_another_search_is_not_reused(folder, region, tmp_path):
    (tmp_path / "data" / "searches" / "mine").mkdir(parents=True)
    path = create(folder, rent(region, name="Mine"), region, "en", data=tmp_path / "data")
    assert path.name == "local-mine-2.yaml"


def test_an_update_keeps_the_other_keys_and_a_copy_of_the_previous_file(folder, region):
    path = folder / "local.yaml"
    text = (ROOT / "config" / "example-buy.yaml").read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    old = yaml.safe_load(text)
    form = {**form_of(load_config(path)), "max_price": 700000, "max_price_with_parking": None}
    stamp = datetime(2030, 1, 2, 3, 4, 5)
    copy = update(path, form, region, "en", version=version_of(path), now=lambda: stamp)
    new = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert copy.read_text(encoding="utf-8") == text and copy.parent.name == "backups"
    assert new["filters"]["max_price"] == 700000
    assert "max_price_with_parking" not in new["filters"]
    for section in ("dedup", "price_reference", "data_dir", "layers_dir"):
        assert new[section] == old[section]
    assert new["http"] == old["http"] and new["read"] == old["read"]
    assert list(search_files(folder)) == ["local"]  # a copy is not a search


def test_a_file_changed_meanwhile_is_not_overwritten(folder, region):
    path = create(folder, rent(region), region, "en")
    version, form = version_of(path), form_of(load_config(path))
    path.write_text(path.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    with pytest.raises(Conflict):
        update(path, form, region, "en", version=version)
    assert path.read_text(encoding="utf-8").endswith("# mine\n")


def test_the_mode_of_a_search_does_not_change(folder, region):
    path = create(folder, rent(region), region, "en")
    with pytest.raises(FormError):
        update(path, buy(region), region, "en", version=version_of(path))
    assert load_config(path).mode == "rent"


@pytest.mark.parametrize(
    "values,expected",
    [
        ({"max_monthly_total": None}, ("max_monthly_total", "err_required")),
        ({"max_monthly_total": 2.6}, ("max_monthly_total", "err_low")),  # typed in thousands
        ({"max_monthly_total": "2000"}, ("max_monthly_total", "err_number")),
        ({"max_monthly_total": True}, ("max_monthly_total", "err_number")),
        ({"max_monthly_total": float("inf")}, ("max_monthly_total", "err_number")),
        ({"name": "  "}, ("name", "err_required")),
        ({"min_bedrooms": 1.5}, ("min_bedrooms", "err_whole")),
        ({"min_discount_pct": 120}, ("min_discount_pct", "err_high")),
        ({"max_condo_fee": 500, "max_condo_fee_exception": 400},
         ("max_condo_fee_exception", "err_low")),
        ({"min_discount_pct": 10, "min_discount_pct_with_parking": 20},
         ("min_discount_pct_with_parking", "err_high")),
        ({"property_types": []}, ("property_types", "err_choose")),
        ({"min_area_by_bedrooms": [[1, 30], [1, 40]]}, ("min_area_by_bedrooms", "err_repeated")),
        ({"sources": []}, ("sources", "err_choose")),
        ({"sources": ["foxter"]}, ("sources", "err_choose")),  # it only sells
        ({"places": [place(name=" ")]}, ("places.0", "err_place_name")),
        ({"places": [place(lat=None)]}, ("places.0", "err_place_point")),
        ({"places": [place(lat=-10.0)]}, ("places.0", "err_place_outside")),
        ({"places": [place(max_straight_km=None)]}, ("places.0", "err_place_limit")),
        ({"places": [place(), place()]}, ("places.1", "err_repeated")),
        ({"tiers": [tier(near="Nowhere", km=2)]}, ("tiers.0", "err_tier_place")),
        ({"tiers": [tier(names=["Azenha"]), tier("P2", ["AZENHA"])]}, ("tiers.1", "err_repeated")),
        ({"tiers": [tier(names=["Azenha"])], "excluded": ["azenha"]}, ("excluded", "err_excluded")),
        ({"only_listed": True}, ("only_listed", "err_only_listed")),
        ({"flood_maps": {}}, ("flood_enabled", "err_flood_maps")),
        ({"flood_maps": {"observed_2024": {"min_distance_m": -1}}},
         ("flood.observed_2024", "err_low")),
        ({"weights": {}}, ("weights", "err_weights")),
        ({"google_sheet_id": "not a sheet"}, ("google_sheet_id", "err_sheet")),
        ({"max_requests_per_site": 0}, ("max_requests_per_site", "err_low")),
    ],
)  # fmt: skip
def test_an_answer_that_cannot_be_used_is_told_by_field(folder, region, values, expected):
    assert expected in problems(folder, region, rent(region, **values))


@pytest.mark.parametrize("broken", [{"places": 3}, {"tiers": "x"}, {"weights": [1]}, {"mode": 1}])
def test_a_form_of_another_shape_is_refused(folder, region, broken):
    assert problems(folder, region, rent(region, **broken))


def test_a_field_whose_parent_is_empty_is_dropped(folder, region):
    form = rent(region, max_condo_fee_exception=700, min_discount_pct_with_parking=5)
    filters = load_config(create(folder, form, region, "en")).filters
    assert filters.max_condo_fee_exception is None
    assert filters.min_discount_pct_with_parking is None


def test_tiers_take_the_order_of_the_form_and_the_rest_goes_last(folder, region):
    tiers = [
        tier("Others", rest=True),
        tier("A", ["Azenha"]),
        tier("B"),
        tier("C", near="Work", km=3),
    ]
    form = rent(region, places=[place()], tiers=tiers)
    cfg = load_config(create(folder, form, region, "en"))
    assert [t.label for t in cfg.tiers] == ["A", "C", "Others"]  # B was left empty
    form["only_listed"] = True
    cfg = load_config(create(folder, form, region, "en"))
    assert [t.label for t in cfg.tiers] == ["A", "C"] and cfg.only_listed_neighborhoods


def test_a_file_whose_only_tier_is_the_rest_keeps_its_name_and_points(folder, region):
    form = rent(region, tiers=[tier("Any", rest=True), tier("Again", rest=True)])
    form["weights"] = {"budget": 75, "neighborhood": 25}
    path = create(folder, form, region, "en")
    cfg = load_config(path)
    assert [t.label for t in cfg.tiers] == ["Any"]  # the first one is the one that counted
    assert cfg.weights == {"budget": 75, "neighborhood": 25}
    update(path, form_of(cfg), region, "en", version=version_of(path))
    assert load_config(path).tiers == cfg.tiers and load_config(path).weights == cfg.weights


def test_the_form_shows_the_tier_of_the_rest_last(folder, region):
    path = create(folder, rent(region, tiers=[tier("A", ["Azenha"])]), region, "en")
    cfg = load_config(path)
    form = form_of(replace(cfg, tiers=cfg.tiers[::-1]))
    assert [t["rest"] for t in form["tiers"]] == [False, True]


def test_a_criterion_with_nothing_to_measure_gets_no_points(folder, region):
    form = rent(region, weights={c: 10 for c in SCORE_CRITERIA}, flood_enabled=False)
    cfg = load_config(create(folder, form, region, "en"))
    assert not {"access", "flood", "condo_fee", "neighborhood"} & set(cfg.weights)
    assert sum(cfg.weights.values()) == 100
    assert set(cfg.flood_maps) == {"observed_2024", "simulation_5_3m"}  # the choice stays


def test_points_already_adding_up_to_100_are_kept():
    kept = {"parking": 12.5, "budget": 87.5, "flood": 0}
    assert points(kept) == {"parking": 12.5, "budget": 87.5}
    assert points({"a": 1, "b": 1, "c": 1}) == {"a": 34, "b": 33, "c": 33}
