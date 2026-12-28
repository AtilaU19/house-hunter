from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest
import yaml

from househunter.cli import main
from househunter.config import ConfigError, FloodMap, load_config

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "example.yaml"
REGIONS = ROOT / "config" / "regions"


def example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


def load(data: dict, tmp_path: Path):
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return load_config(path, regions_dir=REGIONS)


def problems(data: dict, tmp_path: Path) -> str:
    with pytest.raises(ConfigError) as exc:
        load(data, tmp_path)
    return "\n".join(exc.value.problems)


def test_example_config_is_valid():
    cfg = load_config(EXAMPLE)
    assert cfg.mode == "rent"
    assert cfg.region.id == "porto_alegre"
    assert sum(cfg.weights.values()) == 100
    assert [t.label for t in cfg.tiers] == ["P1", "P2", "P3"]
    assert cfg.flood_maps == {"observed_2024": FloodMap(350), "simulation_5_3m": FloodMap(150)}


def test_example_config_carries_no_personal_output():
    # The examples are published; sheet ids belong in config/local*.yaml only.
    for path in (EXAMPLE, ROOT / "config" / "example-buy.yaml"):
        assert load_config(path).output.google_sheet_id is None, path.name


def test_local_config_and_data_are_git_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ("config/local.yaml", "/data/", ".env", "*service-account*.json"):
        assert entry in ignored


def test_all_problems_are_reported_together(tmp_path):
    d = example()
    d["search"]["mode"] = "lease"
    d["sources"] = ["unknown_site"]
    d["http"]["delay_seconds"] = 0.5
    text = problems(d, tmp_path)
    assert "search.mode" in text
    assert "unknown_site" in text
    assert "http.delay_seconds" in text


def test_rent_requires_monthly_total(tmp_path):
    d = example()
    del d["filters"]["max_monthly_total"]
    assert "max_monthly_total is required" in problems(d, tmp_path)


def test_buy_requires_a_price_and_known_criteria(tmp_path):
    d = example()
    d["search"]["mode"] = "buy"
    d["scoring"]["weights"]["view"] = 0
    text = problems(d, tmp_path)
    assert "max_price is required" in text
    assert "'view' is not a criterion" in text and "'budget'" not in text


def test_valid_buy_config(tmp_path):
    d = example()
    d["search"]["mode"] = "buy"
    del d["filters"]["max_monthly_total"]
    d["filters"].update(max_price=400000, max_price_with_parking=450000, max_condo_fee=600)
    d["filters"]["min_area_m2_by_bedrooms"] = {1: 35}
    d["scoring"]["weights"] = {
        "discount": 40,
        "neighborhood": 20,
        "condo_fee": 15,
        "parking": 10,
        "condition": 8,
        "elevator_or_low_floor": 7,
    }
    cfg = load(d, tmp_path)
    assert cfg.filters.min_area_m2_by_bedrooms == {1: 35.0}


def test_weights_must_add_up_to_100(tmp_path):
    d = example()
    d["scoring"]["weights"]["budget"] = 30
    assert "add up to 100, they add up to 105" in problems(d, tmp_path)


def test_neighborhood_in_two_tiers_or_excluded(tmp_path):
    d = example()
    d["neighborhoods"]["excluded"].append("Menino Deus")
    d["neighborhoods"]["tiers"].insert(1, {"label": "PX", "neighborhoods": ["Cidade Baixa"]})
    text = problems(d, tmp_path)
    assert "'Cidade Baixa' is in tiers 'P1' and 'PX'" in text
    assert "'Menino Deus' is both excluded" in text


def test_tier_near_place_must_exist_and_have_radius(tmp_path):
    d = example()
    d["neighborhoods"]["tiers"][1] = {"label": "P2", "near_place": "Nowhere"}
    text = problems(d, tmp_path)
    assert "near_place 'Nowhere' is not one of the places" in text
    assert "near_place needs max_km" in text


def test_place_outside_region(tmp_path):
    d = example()
    d["places"][0].update(lat=-23.55, lon=-46.63)
    assert "outside the region bounding box" in problems(d, tmp_path)


def test_unknown_flood_layer(tmp_path):
    d = example()
    d["flood"]["maps"]["tsunami"] = {}
    text = problems(d, tmp_path)
    assert "'tsunami' is not a flood map of porto_alegre (observed_2024, " in text


@pytest.mark.parametrize("name", ["example.yaml", "example-buy.yaml"])
def test_a_search_of_either_type_chooses_its_flood_maps(tmp_path, name):
    d = yaml.safe_load((ROOT / "config" / name).read_text(encoding="utf-8"))
    maps = {"flood_1941": {"min_distance_m": 0}, "simulation_6_0m": {"required": False}}
    d["flood"] = {"maps": {**maps, "flood_1967": None}}
    chosen = load(d, tmp_path).flood_maps
    assert chosen == {
        "flood_1941": FloodMap(0),
        "simulation_6_0m": FloodMap(150, required=False),
        "flood_1967": FloodMap(150),
    }
    d["flood"] = {"min_distance_m": {"observed_2024": 500}}  # the short form
    assert load(d, tmp_path).flood_maps == {"observed_2024": FloodMap(500)}
    d["flood"] = {"enabled": True}  # none chosen: the region's default maps
    assert list(load(d, tmp_path).flood_maps) == ["observed_2024", "simulation_5_3m"]


@pytest.mark.parametrize(
    "flood, message",
    [
        ({"maps": {}}, "flood.maps is empty"),
        ({"maps": {"flood_1941": {}}, "min_distance_m": {}}, "either maps or min_distance_m"),
        ({"maps": {"flood_1941": {"distance": 5}}}, "flood.maps.flood_1941.distance is not a key"),
        ({"maps": {"flood_1941": 5}}, "'flood.maps.flood_1941' must be a mapping"),
        ({"maps": {"flood_1941": {"min_distance_m": None}}}, "flood.maps.flood_1941.min_dist"),
        ({"maps": {"flood_1941": {"required": "no"}}}, "required must be true or false"),
    ],
)
def test_flood_map_mistakes_are_reported(tmp_path, flood, message):
    d = example()
    d["flood"] = flood
    assert message in problems(d, tmp_path)


def test_flood_points_need_a_flood_map(tmp_path):
    d = example()
    d["scoring"]["weights"] = {"flood": 100}
    assert load(d, tmp_path).weights == {"flood": 100}
    d["flood"] = {"enabled": False}
    assert "scoring.weights has flood" in problems(d, tmp_path)


def test_unknown_region(tmp_path):
    d = example()
    d["search"]["region"] = "atlantis"
    assert "atlantis.yaml" in problems(d, tmp_path)


def test_invalid_types_do_not_crash(tmp_path):
    d = copy.deepcopy(example())
    d["filters"]["min_bedrooms"] = "two"
    d["filters"]["property_types"] = ["castle"]
    d["places"] = "downtown"
    text = problems(d, tmp_path)
    assert "filters.min_bedrooms must be a number" in text
    assert "unknown type 'castle'" in text
    assert "'places' must be a list" in text


def test_cli_check_config(capsys):
    assert main(["--config", str(EXAMPLE), "check-config"]) == 0
    assert "Configuration OK" in capsys.readouterr().out


def test_cli_reports_invalid_config(tmp_path, capsys):
    d = example()
    d["scoring"]["weights"]["budget"] = 0
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(d), encoding="utf-8")
    (tmp_path / "regions").symlink_to(REGIONS)
    assert main(["--config", str(path), "check-config"]) == 1
    assert "add up to 100" in capsys.readouterr().err


def test_cli_has_no_planned_step_left(capsys):
    from househunter.cli import PLANNED_STEPS

    assert PLANNED_STEPS == {}


# --- regressions found by the first review -------------------------------


def region_copy(tmp_path: Path, mutate=None, raw: str | None = None) -> Path:
    """A private copy of the regions folder, optionally with a modified region."""
    rdir = tmp_path / "regions"
    rdir.mkdir()
    data = yaml.safe_load((REGIONS / "porto_alegre.yaml").read_text(encoding="utf-8"))
    if mutate:
        mutate(data)
    text = raw if raw is not None else yaml.safe_dump(data, allow_unicode=True)
    (rdir / "porto_alegre.yaml").write_text(text, encoding="utf-8")
    return rdir


def region_problems(tmp_path: Path, mutate=None, raw: str | None = None) -> str:
    rdir = region_copy(tmp_path, mutate, raw)
    path = tmp_path / "search.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(path, regions_dir=rdir)
    return "\n".join(exc.value.problems)


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda d: d["search"].update(mode=["rent"]), "search.mode must be one of"),
        (lambda d: d["search"].update(mode={"a": 1}), "search.mode must be one of"),
        (
            lambda d: d.update(flood={"min_distance_m": 350}),
            "'flood.min_distance_m' must be a mapping",
        ),
        (
            lambda d: d["neighborhoods"]["tiers"][1].update(near_place=["x"]),
            "near_place must be text",
        ),
        (lambda d: d["filters"].update(require_parking="no"), "require_parking must be true or"),
        (lambda d: d["flood"].update(enabled="false"), "flood.enabled must be true or false"),
        (lambda d: d["places"][0].update(required="false"), "required must be true or false"),
        (lambda d: d["filters"].update(min_bedrooms=None), "filters.min_bedrooms is required"),
        (lambda d: d["filters"].update(min_bedrooms=2.7), "min_bedrooms must be a whole number"),
        (lambda d: d["filters"].update(property_types=[]), "property_types must not be empty"),
        (lambda d: d["scoring"]["weights"].update(budget=None), "weights.budget is required"),
        (lambda d: d["dedup"].update(max_per_building=2.5), "must be a whole number"),
        (lambda d: d.update(sources=["guarida", "guarida"]), "'guarida' is listed more than once"),
        (lambda d: d["search"].update(region="../outside"), "must be a region file name"),
        (lambda d: d["http"].update(max_requests_per_site=float("inf")), "must be a finite number"),
        (lambda d: d["http"].update(delay_seconds=float("nan")), "must be a finite number"),
        (lambda d: d["scoring"]["weights"].update(budget=float("nan")), "must be a finite number"),
        (lambda d: d["filters"].update(min_bedrooms=float("inf")), "must be a finite number"),
        (
            lambda d: d["neighborhoods"].update(excluded=["menino deus"]),
            "'menino deus' is both excluded",
        ),
    ],
)
def test_bad_values_are_reported_not_crashed(tmp_path, mutate, expected):
    d = example()
    mutate(d)
    assert expected in problems(d, tmp_path)


def test_null_weight_does_not_produce_a_misleading_sum(tmp_path):
    d = example()
    d["scoring"]["weights"]["budget"] = None
    assert "add up to" not in problems(d, tmp_path)


@pytest.mark.parametrize(
    "mutate, raw, expected",
    [
        (None, "", "the region file is empty"),
        (lambda r: r.update(neighborhoods=["a"]), None, "neighborhoods' must be a mapping"),
        (
            lambda r: r.update(flood_layers=["observed_2024"]),
            None,
            "flood_layers' must be a mapping",
        ),
        (
            lambda r: r["flood_layers"].update(observed_2024=350),
            None,
            "flood_layers.observed_2024' must be a mapping",
        ),
    ],
)
def test_bad_region_files_are_reported_not_crashed(tmp_path, mutate, raw, expected):
    assert expected in region_problems(tmp_path, mutate, raw)


def test_unreadable_config_files_are_reported(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(b"search:\n  name: \xff\xfe\n")
    for target, expected in ((tmp_path, "cannot read"), (bad, "not UTF-8 text")):
        with pytest.raises(ConfigError) as exc:
            load_config(target, regions_dir=REGIONS)
        assert expected in "\n".join(exc.value.problems)


def test_cli_reports_empty_region_without_traceback(tmp_path, capsys):
    rdir = region_copy(tmp_path, raw="")
    path = tmp_path / "search.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    assert rdir == path.parent / "regions"
    assert main(["--config", str(path), "check-config"]) == 1
    assert "the region file is empty" in capsys.readouterr().err


def test_cache_hours_and_data_dir(tmp_path):
    d = example()
    cfg = load(d, tmp_path)
    assert cfg.http.cache_hours == 24 and cfg.data_dir == Path("data")

    d["http"]["cache_hours"] = 0  # zero turns the cache off; it is not an error
    d["data_dir"] = str(tmp_path / "hh")
    cfg = load(d, tmp_path)
    assert cfg.http.cache_hours == 0 and cfg.data_dir == tmp_path / "hh"

    d["http"]["cache_hours"] = -1
    d["data_dir"] = 3
    text = problems(d, tmp_path)
    assert "http.cache_hours" in text and "data_dir" in text


def status_config(tmp_path: Path) -> Path:
    d = example()
    d["data_dir"] = str(tmp_path / "data")
    shutil.copytree(REGIONS, tmp_path / "regions")
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    return path


def test_cli_status_without_state(tmp_path, capsys):
    assert main(["-c", str(status_config(tmp_path)), "status"]) == 0
    assert "No state yet" in capsys.readouterr().out


def test_cli_status_shows_runs(tmp_path, capsys):
    from househunter.models import Listing
    from househunter.state import StateStore

    cfg_path = status_config(tmp_path)
    (tmp_path / "data").mkdir()
    with StateStore(tmp_path / "data" / "state.sqlite") as store:
        rid = store.start_run("guarida")
        store.record(rid, Listing(source="guarida", source_id="1", url="https://example.org/1"))
        store.finish_run(rid, complete=False, note="stopped at page 3")
        store.start_run("auxiliadora")
    assert main(["-c", str(cfg_path), "status"]) == 0
    out = capsys.readouterr().out
    assert "1 active listings, 0 gone" in out
    assert "partial (stopped at page 3); new 1" in out
    assert "auxiliadora: running or interrupted" in out


def test_cli_status_reports_a_foreign_database(tmp_path, capsys):
    cfg_path = status_config(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "state.sqlite").write_bytes(b"not a database at all, just text" * 10)
    assert main(["-c", str(cfg_path), "status"]) == 1
    assert "Traceback" not in capsys.readouterr().err


def test_contact_and_cache_hours_limits(tmp_path):
    d = example()
    d["http"]["contact"] = "me@example.org\nX-Evil: 1"
    d["http"]["cache_hours"] = 1e12
    text = problems(d, tmp_path)
    assert "http.contact must be a single line" in text
    assert "http.cache_hours must be at most" in text


def test_region_source_settings(tmp_path):
    cfg = load_config(EXAMPLE)
    assert cfg.region.source_settings["guarida"] == {"location": "porto-alegre-rs"}
    text = region_problems(
        tmp_path, lambda d: d["source_settings"].update(nowhere={"location": "x"}, guarida=[])
    )
    assert "source_settings.nowhere is not in 'sources'" in text
    assert "source_settings.guarida" in text


def test_condo_fee_weight_needs_a_condo_limit(tmp_path):
    d = example()
    d["search"]["mode"] = "buy"
    d["filters"].pop("max_monthly_total", None)
    d["filters"]["max_price"] = 400000
    d["filters"]["max_condo_fee"] = None
    d["scoring"]["weights"] = {
        "discount": 40,
        "neighborhood": 20,
        "condo_fee": 15,
        "parking": 10,
        "condition": 8,
        "elevator_or_low_floor": 7,
    }
    assert "max_condo_fee is required" in problems(d, tmp_path)


def test_access_weight_needs_a_measurable_place(tmp_path):
    d = example()
    for p in d["places"]:
        for k in ("max_straight_km", "max_walk_to_stop_m", "max_transit_minutes"):
            p.pop(k, None)
        p["required"] = False
    assert "at least one place needs max_straight_km" in problems(d, tmp_path)


def test_read_max_pages_per_site_defaults_to_100_and_is_loaded(tmp_path):
    assert load_config(EXAMPLE).read_max_pages_per_site == 100
    d = example()
    d["read"]["max_pages_per_site"] = 25
    assert load(d, tmp_path).read_max_pages_per_site == 25
    d["read"].pop("max_pages_per_site")
    assert load(d, tmp_path).read_max_pages_per_site == 100


@pytest.mark.parametrize("value", [0, -3, 2.5, "many", True])
def test_read_max_pages_per_site_must_be_a_whole_number_of_at_least_one(value, tmp_path):
    d = example()
    d["read"]["max_pages_per_site"] = value
    text = problems(d, tmp_path)
    assert "read.max_pages_per_site" in text
