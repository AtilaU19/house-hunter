from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from househunter.cli import main
from househunter.config import ConfigError, load_config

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
    assert cfg.flood_min_distance_m == {"observed_2024": 350, "simulation_5_3m": 150}


def test_example_config_carries_no_personal_output():
    # The example is published; sheet ids belong in config/local.yaml only.
    assert load_config(EXAMPLE).output.google_sheet_id is None


def test_local_config_and_data_are_git_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in ("config/local.yaml", "data/", ".env", "*service-account*.json"):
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


def test_buy_requires_price_and_buy_criteria(tmp_path):
    d = example()
    d["search"]["mode"] = "buy"
    text = problems(d, tmp_path)
    assert "max_price is required" in text
    assert "'budget' is not a buy criterion" in text


def test_valid_buy_config(tmp_path):
    d = example()
    d["search"]["mode"] = "buy"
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
    d["flood"]["min_distance_m"]["tsunami"] = 10
    assert "'tsunami' is not a flood layer" in problems(d, tmp_path)


def test_flood_threshold_override(tmp_path):
    d = example()
    d["flood"]["min_distance_m"] = {"observed_2024": 500}
    cfg = load(d, tmp_path)
    assert cfg.flood_min_distance_m == {"observed_2024": 500, "simulation_5_3m": 150}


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


def test_cli_planned_step_is_explicit(capsys):
    assert main(["--config", str(EXAMPLE), "collect"]) == 2
    assert "planned for stage 2" in capsys.readouterr().err
