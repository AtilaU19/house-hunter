"""Configuration of the buy criteria: filters, only_listed, price_reference,
sales_data, layers_dir and config/example-buy.yaml. Fictitious values only."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from househunter.config import SCORE_CRITERIA, ConfigError, load_config
from househunter.places import layers_dir

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "example.yaml"
EXAMPLE_BUY = ROOT / "config" / "example-buy.yaml"
REGIONS = ROOT / "config" / "regions"


def raw(path: Path = EXAMPLE) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def buy_raw() -> dict:
    return copy.deepcopy(raw(EXAMPLE_BUY))


def load(data: dict, tmp_path: Path, regions: Path = REGIONS):
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return load_config(path, regions_dir=regions)


def problems(data: dict, tmp_path: Path, regions: Path = REGIONS) -> str:
    with pytest.raises(ConfigError) as exc:
        load(data, tmp_path, regions)
    return "\n".join(exc.value.problems)


# --- the examples -------------------------------------------------------------------


def test_example_buy_is_valid_and_exercises_the_new_keys():
    cfg = load_config(EXAMPLE_BUY)
    assert cfg.mode == "buy"
    f = cfg.filters
    assert (f.min_discount_pct, f.min_discount_pct_with_parking) == (10.0, 5.0)
    assert (f.max_condo_fee, f.max_condo_fee_exception) == (850.0, 1000.0)
    assert f.condo_fee_exception_discount_pct == 15.0
    assert cfg.only_listed_neighborhoods is True
    assert cfg.price_reference.source == "sales"
    assert cfg.region.sales is not None
    assert cfg.data_dir == Path("data/buy")
    assert cfg.layers_dir == Path("data/layers")
    assert cfg.output.google_sheet_id is None


def test_example_rent_keeps_the_shared_defaults():
    cfg = load_config(EXAMPLE)
    assert cfg.only_listed_neighborhoods is False
    assert cfg.price_reference.source == "listings"
    assert cfg.layers_dir is None
    assert cfg.filters.min_discount_pct is None


# --- buy-only filters ---------------------------------------------------------------


def test_only_the_price_ceilings_belong_to_one_type_of_search(tmp_path):
    d = raw()
    d["filters"]["max_price_with_parking"] = 200000
    assert "max_price_with_parking applies only to buy searches" in problems(d, tmp_path)
    d = raw()
    d["filters"].update(min_discount_pct=20, max_condo_fee=500)
    d["scoring"]["weights"] = dict.fromkeys(SCORE_CRITERIA, 0) | {"condo_fee": 100}
    cfg = load(d, tmp_path)
    assert cfg.mode == "rent" and cfg.filters.min_discount_pct == 20
    d = buy_raw()
    d["filters"].setdefault("max_condo_fee", 500)
    d["scoring"]["weights"] = dict.fromkeys(SCORE_CRITERIA, 0) | {"extra_bathroom": 100}
    assert load(d, tmp_path).mode == "buy"


def test_discount_percentages_are_between_0_and_100(tmp_path):
    d = buy_raw()
    d["filters"]["min_discount_pct"] = 101
    assert "min_discount_pct must be at most 100" in problems(d, tmp_path)
    d = buy_raw()
    d["filters"]["min_discount_pct"] = -1
    assert "min_discount_pct must be at least 0" in problems(d, tmp_path)


def test_discount_at_the_bounds_is_accepted(tmp_path):
    d = buy_raw()
    d["filters"]["min_discount_pct"] = 100
    d["filters"]["min_discount_pct_with_parking"] = 0
    cfg = load(d, tmp_path)
    assert cfg.filters.min_discount_pct == 100.0
    assert cfg.filters.min_discount_pct_with_parking == 0.0


def test_parking_discount_needs_the_base_and_must_not_be_higher(tmp_path):
    d = buy_raw()
    del d["filters"]["min_discount_pct"]
    assert "requires filters.min_discount_pct" in problems(d, tmp_path)
    d = buy_raw()
    d["filters"]["min_discount_pct_with_parking"] = 11
    assert "must not be higher than filters.min_discount_pct" in problems(d, tmp_path)


def test_parking_discount_equal_to_the_base_is_accepted(tmp_path):
    d = buy_raw()
    d["filters"]["min_discount_pct_with_parking"] = 10
    assert load(d, tmp_path).filters.min_discount_pct_with_parking == 10.0


def test_condo_exception_needs_the_limit_and_is_not_lower(tmp_path):
    d = buy_raw()
    del d["filters"]["max_condo_fee"]
    assert "max_condo_fee_exception requires filters.max_condo_fee" in problems(d, tmp_path)
    d = buy_raw()
    d["filters"]["max_condo_fee_exception"] = 849
    assert "must not be lower than filters.max_condo_fee" in problems(d, tmp_path)


def test_condo_exception_equal_to_the_limit_is_accepted(tmp_path):
    d = buy_raw()
    d["filters"]["max_condo_fee_exception"] = 850
    assert load(d, tmp_path).filters.max_condo_fee_exception == 850.0


def test_exception_discount_needs_the_exception(tmp_path):
    d = buy_raw()
    del d["filters"]["max_condo_fee_exception"]
    text = problems(d, tmp_path)
    assert "condo_fee_exception_discount_pct requires filters.max_condo_fee_exception" in text


# --- only_listed --------------------------------------------------------------------


def test_only_listed_refuses_a_catch_all_tier(tmp_path):
    d = buy_raw()
    d["neighborhoods"]["tiers"].append({"label": "P4"})
    text = problems(d, tmp_path)
    assert "tier 'P4' has neither neighborhoods nor near_place" in text


def test_only_listed_needs_a_tier_with_names(tmp_path):
    d = buy_raw()
    d["neighborhoods"]["tiers"] = [
        {"label": "P1", "near_place": "City center (example)", "max_km": 2}
    ]
    assert "needs at least one tier with neighborhoods" in problems(d, tmp_path)


def test_only_listed_must_be_true_or_false(tmp_path):
    d = buy_raw()
    d["neighborhoods"]["only_listed"] = "yes"
    assert "neighborhoods.only_listed must be true or false" in problems(d, tmp_path)


def test_a_catch_all_tier_is_allowed_when_not_only_listed(tmp_path):
    d = buy_raw()
    d["neighborhoods"]["only_listed"] = False
    d["neighborhoods"]["tiers"].append({"label": "P4"})
    assert load(d, tmp_path).only_listed_neighborhoods is False


def test_names_that_differ_only_in_punctuation_are_duplicates(tmp_path):
    d = buy_raw()
    d["neighborhoods"]["tiers"][0]["neighborhoods"] = ["Mont'Serrat", "Mont Serrat"]
    assert "is listed more than once" in problems(d, tmp_path)


# --- price_reference ----------------------------------------------------------------


def test_price_reference_defaults_come_from_the_spec(tmp_path):
    d = buy_raw()
    del d["price_reference"]
    pr = load(d, tmp_path).price_reference
    assert (pr.source, pr.months, pr.min_samples) == ("listings", 18, 5)


def test_sales_reference_is_refused_in_a_rent_search(tmp_path):
    d = raw()
    d["price_reference"] = {"source": "sales"}
    assert "only for buy searches" in problems(d, tmp_path)


def test_sales_reference_needs_region_sales_data(tmp_path):
    regions = tmp_path / "regions"
    regions.mkdir()
    text = (REGIONS / "porto_alegre.yaml").read_text(encoding="utf-8")
    start = text.index("sales_data:")
    end = text.index("# Public transport schedule")
    (regions / "porto_alegre.yaml").write_text(text[:start] + text[end:], encoding="utf-8")
    assert "has no sales_data" in problems(buy_raw(), tmp_path, regions)


def test_unknown_price_source_and_bad_values_are_reported(tmp_path):
    d = buy_raw()
    d["price_reference"] = {
        "source": "magazines",
        "months": -1,
        "min_samples": 0,
        "min_area_m2": 200,
        "max_area_m2": 100,
        "max_year_built": 0,
    }
    text = problems(d, tmp_path)
    assert "price_reference.source must be one of listings, sales" in text
    assert "price_reference.months must be at least 0" in text
    assert "price_reference.min_samples must be at least 1" in text
    assert "must not be larger than max_area_m2" in text
    assert "price_reference.max_year_built must be greater than zero" in text


def test_min_samples_of_one_is_the_smallest_reference(tmp_path):
    d = buy_raw()
    d["price_reference"]["min_samples"] = 1
    assert load(d, tmp_path).price_reference.min_samples == 1


# --- region sales_data --------------------------------------------------------------


def region_with(tmp_path: Path, mutate) -> Path:
    """A copy of the region file with its sales_data changed by mutate(dict)."""
    regions = tmp_path / "regions"
    regions.mkdir(exist_ok=True)
    data = yaml.safe_load((REGIONS / "porto_alegre.yaml").read_text(encoding="utf-8"))
    mutate(data["sales_data"])
    (regions / "porto_alegre.yaml").write_text(
        yaml.safe_dump(data, allow_unicode=True), encoding="utf-8"
    )
    return regions


GOOD_URL = "https://dadosabertos.poa.br/dataset/x/resource/y/download/itbi-2026.zip"


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda s: s.pop("license"), "sales_data.license is required"),
        (lambda s: s.update(files=[]), "sales_data.files must be a non-empty list"),
        (
            lambda s: s.update(files=["http://dadosabertos.poa.br/a.zip"]),
            "must hold https URLs",
        ),
        (
            lambda s: s.update(files=["https://dadosabertos.poa.br/a.xlsx"]),
            "must end in .zip or .csv",
        ),
        (
            lambda s: s.update(files=[GOOD_URL, GOOD_URL]),
            "has two files named itbi-2026.zip",
        ),
        (lambda s: s.pop("format"), "sales_data.format is required"),
        (
            lambda s: s["format"].update(colunas_extras="x"),
            "sales_data.format: unknown sales format keys: colunas_extras",
        ),
        (lambda s: s["format"].pop("price"), "missing sales format keys: price"),
        (lambda s: s.update(outro="x"), "sales_data.outro is not a key"),
    ],
)
def test_sales_data_problems_are_reported(tmp_path, mutate, expected):
    regions = region_with(
        tmp_path, lambda s: (s.update(files=s.get("files", [GOOD_URL])), mutate(s))
    )
    assert expected in problems(buy_raw(), tmp_path, regions)


def test_sales_data_with_a_csv_file_and_a_query_string_loads(tmp_path):
    regions = region_with(
        tmp_path,
        lambda s: s.update(files=["https://dadosabertos.poa.br/a/vendas.csv?v=2"]),
    )
    cfg = load(buy_raw(), tmp_path, regions)
    assert cfg.region.sales.files == ("https://dadosabertos.poa.br/a/vendas.csv?v=2",)


# --- layers_dir -------------------------------------------------------------------------


def test_layers_dir_defaults_to_the_data_dir(tmp_path):
    cfg = load(raw(), tmp_path)
    assert cfg.layers_dir is None
    assert layers_dir(cfg) == cfg.data_dir / "layers"


def test_layers_dir_is_read_and_used(tmp_path):
    d = raw()
    d["layers_dir"] = str(tmp_path / "shared")
    cfg = load(d, tmp_path)
    assert layers_dir(cfg) == tmp_path / "shared"


# --- keys nobody reads ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(fliters={}), "fliters is not a key (did you mean filters?)"),
        (
            lambda d: d["filters"].update(min_bathroom=2),
            "filters.min_bathroom is not a key (did you mean min_bathrooms?)",
        ),
        (lambda d: d["flood"].update(enable=False), "flood.enable is not a key"),
        (lambda d: d["output"].update(google_sheets_id="x"), "did you mean google_sheet_id?"),
        (lambda d: d["places"][0].update(max_km=2), "places[0].max_km is not a key"),
        (
            lambda d: d["neighborhoods"]["tiers"][0].update(neighborhood=["X"]),
            "neighborhoods.tiers[0].neighborhood is not a key",
        ),
        (lambda d: d["filters"].update(max_price=1), "max_price applies only to buy searches"),
        (
            lambda d: d["price_reference"].update(min_samples=9),
            "price_reference.min_samples applies only to source: sales",
        ),
    ],
)
def test_a_key_that_would_do_nothing_is_an_error(change, message, tmp_path):
    d = raw()
    change(d)
    assert message in problems(d, tmp_path)


def test_a_rent_filter_is_refused_in_a_buy_search(tmp_path):
    d = buy_raw()
    d["filters"]["max_monthly_total"] = 2000
    assert "max_monthly_total applies only to rent searches" in problems(d, tmp_path)
