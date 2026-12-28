"""The terminal wizard: scripted answers, Brazilian numbers, weights, refusals.

Every region here is invented and written under tmp_path. Nothing reads config/local*.yaml
or data/, and nothing reaches the network (conftest blocks it)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
import yaml

from househunter.cli import main
from househunter.config import KEYS, ConfigError, FloodMap, load_config
from househunter.wizard import (
    TEXTS,
    WizardError,
    _Invalid,
    _parse_number,
    _split_100,
    run_wizard,
)

# --- invented regions ------------------------------------------------------------------

BBOX = [-10.0, -20.0, -9.0, -19.0]  # [south, west, north, east]


def write_region(
    directory: Path,
    region_id: str,
    *,
    name: str,
    sources: tuple[str, ...] = ("site_one", "site_two"),
    flood: bool = True,
    sales: bool = True,
    transit: bool = False,
) -> None:
    data: dict = {
        "id": region_id,
        "name": name,
        "country": "XX",
        "bbox": BBOX,
        "sources": list(sources),
    }
    if flood:
        data["flood_layers"] = {
            "flood_a": {
                "name": "Invented flood layer A",
                "name_pt": "Mapa inventado A",
                "default_min_distance_m": 300,
            },
            "flood_b": {"name": "Invented flood layer B", "default_min_distance_m": 120},
            "flood_c": {
                "name": "Invented flood layer C",
                "default_min_distance_m": 80,
                "default": False,
            },
        }
    if sales:
        data["sales_data"] = {
            "license": "Invented",
            "files": ["https://example.invalid/sales.zip"],
            "format": {"price": "valor", "area": "area", "neighborhood": "bairro", "date": "data"},
        }
    if transit:
        data["transit"] = {"license": "Invented", "url": "https://example.invalid/transit.zip"}
    directory.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, allow_unicode=True)
    (directory / f"{region_id}.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def regions(tmp_path: Path) -> Path:
    """One region with flood layers, sales and transit."""
    folder = tmp_path / "regions"
    write_region(folder, "testville", name="Testville, TS", transit=True)
    return folder


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


class Terminal:
    """Scripted answers. An answer that is an exception is raised instead. A question
    with no answer left fails the test."""

    def __init__(self, answers: list):
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.said: list[str] = []

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"unexpected extra question: {prompt!r}")
        item = self.answers.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def say(self, message: str) -> None:
        self.said.append(message)

    def run(self, target: Path, regions_dir: Path, **kwargs) -> Path:
        return run_wizard(target, regions_dir, ask=self.ask, say=self.say, **kwargs)

    def assert_all_used(self) -> None:
        assert self.answers == [], f"answers not used: {self.answers}"


def load(path: Path, regions_dir: Path):
    return load_config(path, regions_dir=regions_dir)


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# --- answer scripts ----------------------------------------------------------------------
# Built from named segments so that the counts stay right. Rent order: mode, name,
# budget, condo fee, discount, bedrooms, bathrooms, area, types, parking, place?, P1,
# excluded, flood use, which maps, each map (distance, required), other criteria,
# importances, sites, sheet, confirm.

RENT_HEAD = ["1", "", "1.500", "", ""]  # mode, name, monthly budget, condo fee, discount
RENT_BASICS = ["", "", "", "", ""]  # bedrooms, bathrooms, area, types, parking
NO_PLACE = [""]  # add a place? no
NO_NAMES = [""]  # P1: stop at once
NO_EXCLUDED = [""]
FLOOD_DEFAULTS = [""] * 6  # flood on, the default maps (A and B), both as offered
NO_EXTRAS = [""]  # criteria of the other type of search: none
RENT_END = ["", "", ""]  # sites (all), sheet (none), confirm (yes)
# With no place and no names the criteria are: budget, flood, price_per_m2, parking,
# extra_bathroom, elevator_or_low_floor.
RENT_SIX = ["5", "", "", "", "", ""]  # budget at 5, the rest at the default 3

MINIMAL_RENT = (
    RENT_HEAD
    + RENT_BASICS
    + NO_PLACE
    + NO_NAMES
    + NO_EXCLUDED
    + FLOOD_DEFAULTS
    + NO_EXTRAS
    + RENT_SIX
    + RENT_END
)
MINIMAL_RENT_WEIGHTS = {
    "budget": 25,
    "flood": 15,
    "price_per_m2": 15,
    "parking": 15,
    "extra_bathroom": 15,
    "elevator_or_low_floor": 15,
}


def test_minimal_rent_writes_a_valid_file(regions, work):
    target = work / "search.yaml"
    term = Terminal(MINIMAL_RENT)
    path = term.run(target, regions)
    term.assert_all_used()
    assert path == target
    assert target.read_text(encoding="utf-8").startswith("# Busca criada")

    data = read_yaml(target)
    assert data["search"] == {"name": "Aluguel em Testville", "mode": "rent", "region": "testville"}
    assert data["filters"]["max_monthly_total"] == 1500
    assert data["filters"]["min_bedrooms"] == 1
    assert data["filters"]["property_types"] == ["apartment"]
    assert data["filters"]["require_parking"] is False
    assert "price_reference" not in data
    assert data["places"] == []
    assert data["neighborhoods"] == {"only_listed": False, "tiers": [{"label": "Outros"}]}
    assert data["flood"] == {
        "enabled": True,
        "maps": {
            "flood_a": {"min_distance_m": 300, "required": True},
            "flood_b": {"min_distance_m": 120, "required": True},
        },
    }
    assert data["scoring"]["weights"] == MINIMAL_RENT_WEIGHTS
    assert data["sources"] == ["site_one", "site_two"]
    assert data["data_dir"] == "data"
    assert data["layers_dir"] == "data/layers"
    assert data["output"]["xlsx_path"] == "data/output.xlsx"
    assert data["output"]["tab"] == "Imóveis (House Hunter)"
    assert data["output"]["google_sheet_id"] is None
    assert data["output"]["language"] == "pt-BR"

    cfg = load(target, regions)
    assert cfg.mode == "rent"
    assert cfg.weights == MINIMAL_RENT_WEIGHTS


def test_full_rent_with_one_place_and_transit(regions, work):
    target = work / "search.yaml"
    answers = [
        "1",  # mode: rent
        "Teste de aluguel",  # name
        "1.500,50",  # budget
        "600",  # max condo fee
        "",  # no exception
        "10",  # min discount
        "",  # the same with parking
        "2",  # bedrooms
        "1",  # bathrooms
        "45",  # area
        "1, 2",  # types: apartment, house
        "s",  # require parking
        "s",  # add a place
        "Trabalho",  # place name
        "-9.5, -19.5",  # coordinates, inside the box
        "",  # straight-line km: default 2
        "s",  # accept a direct line
        "",  # walk to the stop: default 750
        "40",  # door-to-door minutes
        "s",  # required
        "n",  # no more places
        "Bairro Alfa, Bairro Beta",  # P1
        "Bairro Gama",  # P2
        "",  # P3: stop
        "n",  # only these? no: catch-all tier
        "Bairro Zeta",  # excluded
        "s",  # flood on
        "2, 3",  # maps: B and C (C is not a default)
        "250",  # flood B
        "n",  # B only counts points
        "0",  # flood C: outside the area is enough
        "",  # C is required
        "2",  # another criterion, from purchases: the condo fee
        "",  # budget importance: 3
        "",  # neighborhood
        "",  # access
        "",  # flood
        "",  # price per m2
        "",  # parking
        "",  # extra bathroom
        "",  # elevator
        "",  # condo fee
        "2",  # sites: second one
        "https://docs.google.com/spreadsheets" + "/d/1AbCdEfGhIjKlMnOpQrStUv/edit#gid=0",
        "s",  # confirm
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()

    data = read_yaml(target)
    assert data["filters"]["max_monthly_total"] == 1500.5
    assert data["filters"]["min_bedrooms"] == 2
    assert data["filters"]["min_area_m2"] == 45
    assert data["filters"]["property_types"] == ["apartment", "house"]
    assert data["filters"]["require_parking"] is True
    assert data["places"] == [
        {
            "name": "Trabalho",
            "lat": -9.5,
            "lon": -19.5,
            "max_straight_km": 2.0,
            "max_walk_to_stop_m": 750.0,
            "max_transit_minutes": 40.0,
            "required": True,
        }
    ]
    assert data["neighborhoods"] == {
        "only_listed": False,
        "tiers": [
            {"label": "P1", "neighborhoods": ["Bairro Alfa", "Bairro Beta"]},
            {"label": "P2", "neighborhoods": ["Bairro Gama"]},
            {"label": "Outros"},
        ],
        "excluded": ["Bairro Zeta"],
    }
    assert data["flood"] == {
        "enabled": True,
        "maps": {
            "flood_b": {"min_distance_m": 250, "required": False},
            "flood_c": {"min_distance_m": 0, "required": True},
        },
    }
    assert data["filters"]["max_condo_fee"] == 600 and data["filters"]["min_discount_pct"] == 10
    weights = data["scoring"]["weights"]
    assert sum(weights.values()) == 100
    assert set(weights) == {
        "budget",
        "neighborhood",
        "access",
        "flood",
        "price_per_m2",
        "parking",
        "extra_bathroom",
        "elevator_or_low_floor",
        "condo_fee",
    }
    assert data["sources"] == ["site_two"]
    assert data["output"]["google_sheet_id"] == "1AbCdEfGhIjKlMnOpQrStUv"

    cfg = load(target, regions)
    assert len(cfg.places) == 1
    assert cfg.places[0].max_walk_to_stop_m == 750
    assert cfg.flood_maps == {"flood_b": FloodMap(250, False), "flood_c": FloodMap(0, True)}
    said = "\n".join(term.said)
    assert "1. Mapa inventado A *" in said and "3. Invented flood layer C\n" in said
    assert "250 m de Invented flood layer B (só pontua)" in said
    assert cfg.only_listed_neighborhoods is False


def test_minimal_buy_uses_real_sales_and_no_flood(tmp_path, work):
    regions = tmp_path / "regions"
    write_region(regions, "testville", name="Testville, TS", flood=False, sales=True)
    target = work / "search.yaml"
    answers = [
        "2",  # buy
        "",  # name: Compra em Testville
        "310.000",  # max price
        "",  # higher ceiling with parking: none
        "",  # max condo fee: none
        "",  # min discount: none
        "",  # real sales as the reference: yes
        "",  # bedrooms
        "",  # bathrooms
        "",  # area
        "",  # types
        "",  # parking
        "",  # place: no
        "",  # P1: stop
        "",  # excluded: none
        "",  # other criteria: none
        "",  # discount importance
        "",  # parking
        "",  # condition
        "",  # elevator
        "",  # sites: all
        "",  # sheet: none
        "",  # confirm
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()

    data = read_yaml(target)
    assert data["search"]["mode"] == "buy"
    assert data["filters"]["max_price"] == 310000
    assert data["price_reference"] == {"source": "sales", "months": 18, "min_samples": 5}
    assert data["flood"] == {"enabled": False}
    assert data["scoring"]["weights"] == {
        "discount": 25,
        "parking": 25,
        "condition": 25,
        "elevator_or_low_floor": 25,
    }
    assert data["data_dir"] == "data/buy"
    assert data["output"]["xlsx_path"] == "data/buy/output.xlsx"
    assert data["output"]["tab"] == "Compra (House Hunter)"
    load(target, regions)


def test_full_buy_with_every_ceiling_and_a_place(regions, work):
    target = work / "search.yaml"
    answers = [
        "2",  # buy
        "Compra de teste",  # name
        "310.000",  # max price
        "340.000",  # ceiling with parking
        "800",  # max condo fee
        "1.000",  # condo exception ceiling
        "15",  # its discount
        "10",  # min discount
        "5",  # min discount with parking
        "s",  # real sales as the reference
        "2",  # bedrooms
        "1",  # bathrooms
        "60",  # area
        "apartamento",  # types, by Portuguese name
        "n",  # parking not required
        "s",  # add a place
        "Escola",  # place name
        "-9.4, -19.4",  # coordinates
        "",  # straight km: default 2
        "n",  # no direct line
        "n",  # not required
        "n",  # no more places
        "Bairro Alfa, Bairro Beta",  # P1
        "Bairro Gama",  # P2
        "",  # P3: stop
        "s",  # only these neighborhoods
        "",  # excluded: none
        "s",  # flood on
        "1",  # only map A
        "",  # its default distance
        "",  # required
        "",  # other criteria: none
        "5",  # discount
        "",  # neighborhood
        "",  # access
        "",  # flood
        "",  # condo fee
        "",  # parking
        "",  # condition
        "",  # elevator
        "site_one",  # sites, by name
        "",  # sheet: none
        "s",  # confirm
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()

    data = read_yaml(target)
    f = data["filters"]
    assert f["max_price"] == 310000
    assert f["max_price_with_parking"] == 340000
    assert f["max_condo_fee"] == 800
    assert f["max_condo_fee_exception"] == 1000
    assert f["condo_fee_exception_discount_pct"] == 15
    assert f["min_discount_pct"] == 10
    assert f["min_discount_pct_with_parking"] == 5
    assert f["min_area_m2"] == 60
    assert data["places"] == [
        {"name": "Escola", "lat": -9.4, "lon": -19.4, "max_straight_km": 2.0, "required": False}
    ]
    assert data["neighborhoods"]["only_listed"] is True
    assert [t["label"] for t in data["neighborhoods"]["tiers"]] == ["P1", "P2"]
    assert data["scoring"]["weights"] == {
        "discount": 19,
        "neighborhood": 12,
        "access": 12,
        "flood": 12,
        "condo_fee": 12,
        "parking": 11,
        "condition": 11,
        "elevator_or_low_floor": 11,
    }
    assert data["flood"]["maps"] == {"flood_a": {"min_distance_m": 300, "required": True}}
    assert data["sources"] == ["site_one"]
    cfg = load(target, regions)
    assert cfg.only_listed_neighborhoods is True
    assert cfg.filters.max_condo_fee_exception == 1000


def test_english_minimal_rent(regions, work):
    target = work / "search.yaml"
    term = Terminal(MINIMAL_RENT)
    term.run(target, regions, language="en")
    term.assert_all_used()

    assert any("Search type" in p for p in term.prompts)
    assert any("Rent in Testville" in p for p in term.prompts)
    data = read_yaml(target)
    assert data["search"]["name"] == "Rent in Testville"
    assert data["output"]["language"] == "en"
    assert data["output"]["tab"] == "Rentals (House Hunter)"
    load(target, regions)


def test_region_choice_by_number(tmp_path, work):
    regions = tmp_path / "regions"
    write_region(regions, "alpha", name="Alphaville, AA", flood=False, sales=False)
    write_region(regions, "beta", name="Betaville, BB", flood=False, sales=False)
    target = work / "search.yaml"
    answers = [
        "1",  # rent
        "2",  # second region
        "",  # name
        *RENT_HEAD[2:],  # budget, condo fee, discount
        *RENT_BASICS,
        *NO_PLACE,
        *NO_NAMES,
        *NO_EXCLUDED,
        *NO_EXTRAS,
        *["", "", "", "", ""],  # five importances at the default (no flood map)
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    data = read_yaml(target)
    assert data["search"]["region"] == "beta"
    assert data["search"]["name"] == "Aluguel em Betaville"


# --- invalid answers and help ------------------------------------------------------------


def test_invalid_answers_are_asked_again_with_the_reason(regions, work):
    target = work / "search.yaml"
    answers = [
        "3",  # not a mode
        "1",
        "",  # name default
        "",  # budget is required
        "abc",  # not a number
        "?",  # help, then ask again
        "1.500",
        *MINIMAL_RENT[3:],
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()

    said = "\n".join(term.said)
    assert "responda 1 (aluguel) ou 2 (compra)" in said
    assert "a resposta é obrigatória" in said
    assert "escreva um número" in said
    assert TEXTS["pt-BR"]["h_budget_rent"] in said
    assert read_yaml(target)["filters"]["max_monthly_total"] == 1500


def test_place_outside_the_region_is_asked_again(regions, work):
    target = work / "search.yaml"
    answers = [
        *RENT_HEAD,
        *RENT_BASICS,
        "s",  # add a place
        "Lugar",  # name
        "-5, -5",  # outside the box: asked again
        "-9.5, -19.5",  # inside
        "",  # straight km: default 2
        "s",  # direct line (the region has transit)
        "",  # walk: default
        "",  # minutes: no limit
        "s",  # required
        "n",  # no more places
        *NO_NAMES,
        *NO_EXCLUDED,
        *FLOOD_DEFAULTS,
        *NO_EXTRAS,
        # with a place: budget, access, flood, price_per_m2, parking, extra_bathroom, elevator
        *[""] * 7,
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    assert any("fora da região" in m for m in term.said)
    assert read_yaml(target)["places"][0]["lat"] == -9.5


def test_all_zero_importances_are_asked_again(regions, work):
    target = work / "search.yaml"
    answers = [
        *MINIMAL_RENT[: -len(RENT_SIX + RENT_END)],  # up to the importances
        "0",
        "0",
        "0",
        "0",
        "0",
        "0",  # all zero: refused, asked again
        "1",
        "",
        "",
        "",
        "",
        "",
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    assert TEXTS["pt-BR"]["all_zero"] in term.said
    assert sum(read_yaml(target)["scoring"]["weights"].values()) == 100


@pytest.mark.parametrize(
    "raw, value",
    [
        ("2.750", 2750.0),
        ("2750", 2750.0),
        ("2.750,50", 2750.5),
        ("R$ 2.750", 2750.0),
        ("R$ 2.750,25", 2750.25),
        ("1.500.000", 1500000.0),
        ("2,5", 2.5),
        ("2.5", 2.5),
        ("-9,5", -9.5),
    ],
)
def test_brazilian_numbers_are_read(raw, value):
    assert _parse_number(raw) == pytest.approx(value)


@pytest.mark.parametrize("raw", ["abc", "2,60.0", "2..5", "R$"])
def test_bad_numbers_are_refused(raw):
    with pytest.raises(_Invalid):
        _parse_number(raw)


@pytest.mark.parametrize("raw, value", [("2.750", 2750), ("R$ 2.750", 2750), ("2750,0", 2750)])
def test_brazilian_budget_reaches_the_file(raw, value, regions, work):
    target = work / "search.yaml"
    answers = list(MINIMAL_RENT)
    answers[2] = raw
    Terminal(answers).run(target, regions)
    assert read_yaml(target)["filters"]["max_monthly_total"] == value


# --- weights ------------------------------------------------------------------------------


def test_weights_always_add_up_to_100():
    rng = random.Random(20241223)
    for _ in range(2000):
        size = rng.randint(1, 7)
        importances = {f"c{i}": rng.randint(0, 5) for i in range(size)}
        if sum(importances.values()) == 0:
            importances["c0"] = 1
        points = _split_100(importances)
        assert sum(points.values()) == 100
        total = sum(importances.values())
        for key, value in importances.items():
            assert points[key] >= 0
            if value == 0:
                assert points[key] == 0
            assert abs(points[key] - 100 * value / total) < 1


def test_split_refuses_all_zero():
    with pytest.raises(ValueError):
        _split_100({"a": 0, "b": 0})


# --- refusals that write nothing ---------------------------------------------------------


def test_existing_target_is_never_touched(regions, work):
    target = work / "search.yaml"
    target.write_text("keep me\n", encoding="utf-8")
    term = Terminal([])
    with pytest.raises(WizardError):
        term.run(target, regions)
    assert term.prompts == []
    assert target.read_text(encoding="utf-8") == "keep me\n"
    assert sorted(p.name for p in work.iterdir()) == ["search.yaml"]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), EOFError()])
def test_ctrl_c_or_end_of_input_writes_nothing(regions, work, interrupt):
    target = work / "search.yaml"
    term = Terminal(["1", "", interrupt])
    with pytest.raises(WizardError):
        term.run(target, regions)
    assert not target.exists()
    assert list(work.iterdir()) == []


def test_refusing_the_summary_writes_nothing(regions, work):
    target = work / "search.yaml"
    answers = [*MINIMAL_RENT[:-1], "n"]
    term = Terminal(answers)
    with pytest.raises(WizardError):
        term.run(target, regions)
    assert not target.exists()
    assert list(work.iterdir()) == []


def test_duplicate_neighborhood_is_refused_and_asked_again(regions, work):
    target = work / "search.yaml"
    answers = [
        *RENT_HEAD,
        *RENT_BASICS,
        *NO_PLACE,
        "Alfa, Beta",  # P1
        "beta, Gama",  # P2: "beta" is already in P1, refused
        "Gama",  # P2 again
        "",  # P3: stop
        "n",  # only these? no
        *NO_EXCLUDED,
        *FLOOD_DEFAULTS,
        *NO_EXTRAS,
        *[""] * 7,  # seven importances: no place, so no access
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    assert any("beta já foi usado" in m for m in term.said)
    tiers = read_yaml(target)["neighborhoods"]["tiers"]
    assert tiers[1] == {"label": "P2", "neighborhoods": ["Gama"]}


def test_neighborhood_comparison_uses_name_key(regions, work):
    target = work / "search.yaml"
    answers = [
        *RENT_HEAD,
        *RENT_BASICS,
        *NO_PLACE,
        "Mont'Serrat",  # P1
        "MONTSERRAT",  # same key as the one above: refused
        "",  # P2: stop
        "n",  # only these? no
        *NO_EXCLUDED,
        *FLOOD_DEFAULTS,
        *NO_EXTRAS,
        *[""] * 7,
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    assert any("MONTSERRAT já foi usado" in m for m in term.said)
    assert read_yaml(target)["neighborhoods"]["tiers"][0]["neighborhoods"] == ["Mont'Serrat"]


def test_missing_region_file_is_refused(tmp_path, work):
    empty = tmp_path / "regions"
    empty.mkdir()
    term = Terminal([])
    with pytest.raises(WizardError):
        term.run(work / "search.yaml", empty)
    assert term.prompts == []


def test_unknown_language_is_refused(regions, work):
    with pytest.raises(WizardError):
        Terminal([]).run(work / "search.yaml", regions, language="fr")


def test_result_that_fails_the_loader_is_removed(regions, work, monkeypatch):
    def refuse(path, regions_dir):
        assert path.exists()
        raise ConfigError(["invented problem"])

    monkeypatch.setattr("househunter.wizard.load_config", refuse)
    with pytest.raises(WizardError, match="invented problem"):
        Terminal(MINIMAL_RENT).run(work / "search.yaml", regions)
    assert list(work.iterdir()) == []


def test_region_without_any_site_is_refused_before_the_questions(tmp_path, work):
    regions = tmp_path / "regions"
    write_region(regions, "nosites", name="Nosites, NS", sources=(), flood=False, sales=False)
    terminal = Terminal(["1"])
    with pytest.raises(WizardError, match="sources"):
        terminal.run(work / "search.yaml", regions)
    assert list(work.iterdir()) == []


def test_a_map_out_of_the_list_is_asked_again_and_all_takes_every_one(regions, work):
    target = work / "search.yaml"
    start = MINIMAL_RENT.index("5") - len(NO_EXTRAS) - len(FLOOD_DEFAULTS)
    answers = [
        *MINIMAL_RENT[:start],
        "s",  # flood on
        "1, 9",  # there is no map 9
        "todos",
        *[""] * 6,  # distance and required of the three maps
        *NO_EXTRAS,
        *RENT_SIX,
        *RENT_END,
    ]
    term = Terminal(answers)
    term.run(target, regions)
    term.assert_all_used()
    assert any("número da lista" in m for m in term.said)
    assert list(read_yaml(target)["flood"]["maps"]) == ["flood_a", "flood_b", "flood_c"]


# --- texts --------------------------------------------------------------------------------


def test_text_keys_are_the_same_in_every_language():
    assert set(TEXTS["pt-BR"]) == set(TEXTS["en"])
    for language, texts in TEXTS.items():
        empty = [key for key, value in texts.items() if not value.strip()]
        assert empty == [], f"{language} has empty texts: {empty}"


# --- sites and command line ---------------------------------------------------------------


def test_sites_that_do_not_collect_this_mode_are_left_out(tmp_path, work):
    regions = tmp_path / "regions"
    write_region(
        regions,
        "mixed",
        name="Mixed, MX",
        sources=("guarida", "leindecker", "site_one"),
        flood=False,
        sales=False,
    )
    # mode, name, price, higher ceiling, condo, discount; five basics; place, P1, excluded;
    # other criteria, discount, parking, elevator, condition; sites, sheet, confirm.
    terminal = Terminal(
        ["2", "", "310.000", "", "", ""] + [""] * 5 + [""] * 3 + [""] * 5 + [""] * 3
    )
    path = terminal.run(work / "buy.yaml", regions)
    terminal.assert_all_used()
    # A site with no collector stays: its pages can be saved and imported.
    assert read_yaml(path)["sources"] == ["leindecker", "site_one"]
    assert any("guarida" in line for line in terminal.said)


def test_region_with_no_site_for_the_mode_is_refused_early(tmp_path, work):
    regions = tmp_path / "regions"
    write_region(regions, "rentonly", name="Rentonly, RO", sources=("guarida",))
    terminal = Terminal(["2"])
    with pytest.raises(WizardError, match="Rentonly, RO"):
        terminal.run(work / "buy.yaml", regions)
    assert list(work.iterdir()) == []


def test_init_command_writes_the_file_and_never_overwrites(tmp_path, monkeypatch, capsys):
    write_region(tmp_path / "regions", "testville", name="Testville, TS")
    answers = list(MINIMAL_RENT)
    monkeypatch.setattr("builtins.input", lambda prompt: answers.pop(0))
    target = tmp_path / "local.yaml"
    assert main(["-c", str(target), "init"]) == 0
    before = target.read_bytes()
    assert main(["-c", str(target), "check-config"]) == 0
    assert main(["-c", str(target), "init"]) == 1
    assert "já existe" in capsys.readouterr().err
    assert target.read_bytes() == before


@pytest.mark.parametrize("raw", ["1,500", "310,000", "0,250"])
def test_a_comma_before_three_digits_is_not_guessed(raw):
    with pytest.raises(_Invalid) as caught:
        _parse_number(raw)
    assert caught.value.key == "err_comma"


def test_a_ceiling_too_low_to_be_one_is_asked_again(regions, work):
    answers = ["1", "", "1.5", "1,500", *MINIMAL_RENT[2:]]
    terminal = Terminal(answers)
    path = terminal.run(work / "search.yaml", regions)
    terminal.assert_all_used()
    assert read_yaml(path)["filters"]["max_monthly_total"] == 1500


@pytest.mark.parametrize("language", ["pt-BR", "en"])
def test_the_summary_shows_every_filter_that_can_drop_a_listing(regions, work, language):
    terminal = Terminal(MINIMAL_RENT)
    terminal.run(work / "search.yaml", regions, language=language)
    said = "\n".join(terminal.said)
    assert "apartment" in said
    assert "300 m" in said and "Invented flood layer B" in said
    filters = [k for k in KEYS["filters"] if k not in ("min_area_m2_by_bedrooms", "property_types")]
    for key in filters:  # the ceilings have a line of their own
        assert key in ("max_monthly_total", "max_price") or "f_" + key in TEXTS[language], key
