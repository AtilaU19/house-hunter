"""Stage 6: the score step on the state database (invented listings)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from househunter.config import FloodMap, load_config
from househunter.models import Listing
from househunter.rank import (
    MIN_REFERENCE_SAMPLES,
    candidate,
    price_references,
    rank,
    run_score,
)
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]


def cfg(**changes):
    base = load_config(ROOT / "config" / "example.yaml")
    return replace(base, **changes)


def listing(source, sid, **kw):
    base = dict(
        source=source,
        source_id=sid,
        url=f"https://{source}.example.org/{sid}",
        rent=1500,
        condo_fee=300,
        property_tax=50,
        other_fees=0.0,
        area_m2=60,
        bedrooms=2,
        bathrooms=1,
        parking_spaces=1,
        property_type="apartment",
        lat=-30.03,
        lon=-51.22,
        street="Rua Exemplo",
        number="10",
    )
    base.update(kw)
    return Listing(**base)


def seed(store, *listings):
    for source in sorted({x.source for x in listings}):
        run = store.start_run(source)
        for x in listings:
            if x.source == source:
                store.record(run, x)
        store.finish_run(run, complete=False)


def place(store, key, neighborhood, observed=1000.0, simulated=1000.0):
    store.save_location(key, -30.03, -51.22, neighborhood)
    store.save_flood(key, {"observed_2024": observed, "simulation_5_3m": simulated})


def test_price_references_need_enough_samples():
    rows = [(listing("a", str(i), rent=1000 + i, area_m2=50), "Bairro A") for i in range(5)]
    rows += [(listing("b", "x", rent=3000, area_m2=50), "Bairro B")]
    refs = price_references(rows, "rent")
    assert set(refs) == {"Bairro A"} and refs["Bairro A"] == 1002 / 50
    assert MIN_REFERENCE_SAMPLES == 5


def test_rank_picks_the_best_listing_of_a_group_and_keeps_the_others(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            listing("guarida", "1", rent=1500),
            listing("auxiliadora", "9", rent=1400),  # same property, cheaper here
            listing("guarida", "2", rent=9000, street="Rua Outra", number="5"),  # over budget
        )
        for key in ("guarida:1", "auxiliadora:9", "guarida:2"):
            place(store, key, "Cidade Baixa")
        store.replace_groups(
            [
                (("auxiliadora:9", "guarida:1"), "auxiliadora:9", ("same building",)),
                (("guarida:2",), "guarida:2", ()),
            ]
        )
        ranked, ungrouped = rank(cfg(), store)
    assert ungrouped == 0
    first, second = ranked
    assert first.key == "auxiliadora:9" and first.members == ("auxiliadora:9", "guarida:1")
    assert first.result.passes and first.result.tier == "P1"
    assert not second.result.passes
    assert "monthly total above budget" in second.result.failures


def test_the_score_says_when_a_chosen_flood_map_was_not_measured(tmp_path):
    said = []
    maps = {"observed_2024": FloodMap(350), "flood_1941": FloodMap(150)}
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"))
        place(store, "guarida:1", "Cidade Baixa")
        run_score(replace(cfg(), flood_maps=maps), store=store, report=said.append)
        assert any("no distance measured to flood_1941: run house-hunter flood" in s for s in said)
        said.clear()
        run_score(cfg(), store=store, report=said.append)
        assert not any("no distance measured" in s for s in said)
        store.save_flood("guarida:1", {})  # located, and the flood step never ran
        run_score(cfg(), store=store, report=said.append)
        assert any("measured to observed_2024, simulation_5_3m" in s for s in said)


def test_flood_proximity_fails_and_unknown_flood_is_to_confirm(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"), listing("guarida", "2", number="20"))
        place(store, "guarida:1", "Cidade Baixa", observed=100.0)  # 100 m < 350 m
        store.save_location("guarida:2", -30.03, -51.22, "Cidade Baixa")  # no flood rows
        ranked, _ = rank(cfg(), store)
    by_key = {r.key: r.result for r in ranked}
    assert "near flood area (observed_2024)" in by_key["guarida:1"].failures
    assert by_key["guarida:2"].passes and "flood distance" in by_key["guarida:2"].to_confirm


def test_per_building_limit_caps_passing_properties(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        units = [
            listing("guarida", str(i), rent=1400 + i * 10, area_m2=60 + i * 5) for i in range(4)
        ]
        seed(store, *units)
        for u in units:
            place(store, u.key, "Cidade Baixa")
        store.replace_groups([((u.key,), "guarida:0", ()) for u in units])  # one building
        ranked, _ = rank(cfg(max_per_building=2), store)
    kept = [r for r in ranked if r.result.passes and not r.capped]
    assert len(kept) == 2 and sum(r.capped for r in ranked) == 2


def test_listings_without_a_group_are_their_own_property(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"))
        place(store, "guarida:1", "Cidade Baixa")
        ranked, ungrouped = rank(cfg(), store)
    assert ungrouped == 1 and ranked[0].members == ("guarida:1",)


def test_run_score_stores_results_in_order(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"), listing("guarida", "2", rent=2100, number="30"))
        for key in ("guarida:1", "guarida:2"):
            place(store, key, "Cidade Baixa")
        lines = []
        outcome = run_score(cfg(), store=store, report=lines.append)
        results = store.results()
    assert outcome.properties == 2 and outcome.passing == 2
    assert [r["position"] for r in results] == [1, 2]
    assert results[0]["key"] == "guarida:1"  # cheaper: more budget points
    assert results[0]["result"]["score"] >= results[1]["result"]["score"]
    assert any("2 properties scored" in line for line in lines)


def test_unknown_values_never_fail_a_property(tmp_path):
    bare = Listing(source="guarida", source_id="1", url="https://guarida.example.org/1")
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, bare)
        ranked, _ = rank(cfg(), store)
    (only,) = ranked
    assert only.result.passes and only.result.score == 0
    assert "rent" in only.result.to_confirm and "flood distance" in only.result.to_confirm


# -- regressions from the stage 6 review ---------------------------------------------


def test_a_failing_property_never_counts_against_the_building_limit(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        units = [
            listing("guarida", "0", rent=9000),  # fails: over budget
            listing("guarida", "1", rent=1400, area_m2=61),
            listing("guarida", "2", rent=1450, area_m2=70),
        ]
        seed(store, *units)
        for u in units:
            place(store, u.key, "Cidade Baixa")
        store.replace_groups([((u.key,), "guarida:0", ()) for u in units])
        ranked, _ = rank(cfg(max_per_building=2), store)
    kept = [r.key for r in ranked if r.result.passes and not r.capped]
    assert kept == ["guarida:1", "guarida:2"] and not any(r.capped for r in ranked)
    assert ranked[-1].key == "guarida:0"  # a failing property ranks after every passing one


def test_price_reference_counts_each_property_once(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        copies = [listing(s, "1", rent=600, area_m2=10) for s in ("a", "b", "c", "d", "e")]
        seed(store, *copies)
        for x in copies:
            place(store, x.key, "Cidade Baixa")
        store.replace_groups([(tuple(sorted(x.key for x in copies)), "a:1", ())])
        ranked, _ = rank(cfg(), store)
    # One property is one sample: below the 5 needed, so no reference.
    assert "price per m2" in ranked[0].result.to_confirm


def test_score_groups_new_listings_first(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"), listing("auxiliadora", "9", rent=1450))
        for key in ("guarida:1", "auxiliadora:9"):
            place(store, key, "Cidade Baixa")
        lines = []
        outcome = run_score(cfg(), store=store, report=lines.append)
    assert any("running dedup first" in line for line in lines)
    assert outcome.properties == 1 and outcome.ungrouped == 0


def test_schema_4_database_is_upgraded_to_hold_results(tmp_path):
    import sqlite3

    path = tmp_path / "s.sqlite"
    with StateStore(path) as store:
        seed(store, listing("guarida", "1"))
    db = sqlite3.connect(path)
    db.execute("DROP TABLE results")
    db.execute("DROP TABLE price_references")  # added in schema 6
    db.execute("DROP TABLE transit")  # added in schema 7
    db.execute("ALTER TABLE locations DROP COLUMN basis")  # added in schema 8
    db.execute("ALTER TABLE flood DROP COLUMN basis")
    db.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with StateStore(path) as store:
        store.replace_results([{"group_id": "g", "key": "guarida:1", "position": 1, "x": 2}])
        assert store.results()[0]["x"] == 2
        store.replace_results([])
        assert store.results() == []


def test_cli_score(tmp_path, capsys):
    import shutil

    import yaml

    from househunter.cli import main

    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    data["data_dir"] = str(tmp_path / "data")
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "regions")
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert main(["-c", str(path), "score"]) == 0
    assert "0 properties scored" in capsys.readouterr().out


def test_stored_location_and_flood_for_other_coordinates_are_not_used(tmp_path):
    """Rows written by an older version for a site's default point (outside the
    region) must not make the property 'far from the flood' or place it."""
    with StateStore(tmp_path / "s.sqlite") as store:
        far = listing("auxiliadora", "1", lat=-13.901082, lon=-50.713422)
        seed(store, far)
        store.save_location(far.key, -13.901082, -50.713422, "Cidade Baixa")
        store.save_flood(far.key, {"observed_2024": None, "simulation_5_3m": None})
        ranked, _ = rank(cfg(), store)
    (only,) = ranked
    assert "flood distance" in only.result.to_confirm
    assert only.result.tier is None and "neighborhood" in only.result.to_confirm


def test_two_listings_at_a_default_point_are_not_one_building(tmp_path):
    from househunter.dedup_step import run_dedup

    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            listing("auxiliadora", "1", lat=-13.901082, lon=-50.713422, street=None, number=None),
            listing("guarida", "2", lat=-13.901082, lon=-50.713422, street=None, number=None),
        )
        run_dedup(cfg(), store=store, report=lambda _: None)
        buildings = {g["building"] for g in store.groups()}
    assert len(buildings) == 2


def test_candidate_knows_whether_the_text_was_read():
    x = listing("guarida", "1")

    def built(details):
        return candidate(x, details, None, {}, {}, "rent").text

    assert built(None) == "not read"  # page never read
    assert built({"description": "  ", "features": {}}) == "empty"  # page without text
    assert built({"description": None, "features": {"elevator": True}}) == "empty"
    assert built({"description": "Apartamento com 2 dormitórios.", "features": {}}) == "read"
