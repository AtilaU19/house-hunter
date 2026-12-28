"""Stage 4: the dedup step on the state database (invented listings)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from househunter.config import load_config
from househunter.dedup_step import run_dedup
from househunter.models import Listing
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]


def listing(source, sid, **kw):
    base = dict(
        source=source,
        source_id=sid,
        url=f"https://{source}.example.org/{sid}",
        street="Rua Exemplo",
        number="100",
        bedrooms=2,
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


def test_run_dedup_groups_and_replaces(tmp_path):
    cfg = load_config(ROOT / "config" / "example.yaml")
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(
            store,
            listing("guarida", "1", area_m2=60, rent=1500),
            listing("auxiliadora", "9", area_m2=61, rent=1550),
            listing("guarida", "2", area_m2=90, rent=2400, number="300"),
        )
        lines = []
        outcome = run_dedup(cfg, store=store, report=lines.append)
        assert (outcome.listings, outcome.properties, outcome.joined) == (3, 2, 1)
        groups = {tuple(g["keys"]): g for g in store.groups()}
        assert ("auxiliadora:9", "guarida:1") in groups
        assert groups[("auxiliadora:9", "guarida:1")]["id"] == "auxiliadora:9"
        assert "3 active listings are 2 properties" in lines[0]
        # A second run replaces the groups instead of adding to them.
        run_dedup(cfg, store=store, report=lambda _: None)
        assert len(store.groups()) == 2


def test_page_values_are_used_for_grouping(tmp_path):
    cfg = load_config(ROOT / "config" / "example.yaml")
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1", area_m2=None), listing("auxiliadora", "9", area_m2=61))
        store.save_details(
            "guarida:1",
            removed=False,
            description=None,
            site_features=[],
            features={},
            page_listing=listing("guarida", "1", area_m2=60),
        )
        outcome = run_dedup(cfg, store=store, report=lambda _: None)
    assert outcome.joined == 1


def test_schema_2_database_is_upgraded(tmp_path):
    path = tmp_path / "s.sqlite"
    with StateStore(path) as store:
        seed(store, listing("guarida", "1"))
    db = sqlite3.connect(path)
    for table in (
        "groups",
        "locations",
        "flood",
        "results",
        "price_references",
        "transit",
    ):  # after 2
        db.execute(f"DROP TABLE {table}")
    db.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with StateStore(path) as store:
        store.replace_groups([(("guarida:1",), "guarida:1", ())])
        assert store.groups()[0]["keys"] == ["guarida:1"]


def test_groups_of_gone_listings_are_left_out(tmp_path):
    with StateStore(tmp_path / "s.sqlite") as store:
        seed(store, listing("guarida", "1"), listing("guarida", "2"))
        store.replace_groups([(("guarida:1",), "guarida:1", ()), (("guarida:2",), "guarida:2", ())])
        run = store.start_run("guarida")
        store.record(run, listing("guarida", "1"))
        store.finish_run(run, complete=True)  # guarida:2 goes gone
        assert [g["keys"] for g in store.groups()] == [["guarida:1"]]
