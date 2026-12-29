from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from househunter.models import Listing
from househunter.state import SCHEMA_VERSION, ChangeKind, StateError, StateStore


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        self.t += timedelta(minutes=1)
        return self.t


def ad(source_id="1", source="example", **kw) -> Listing:
    return Listing(source=source, source_id=source_id, url=f"https://example.org/{source_id}", **kw)


@pytest.fixture
def store(tmp_path):
    with StateStore(tmp_path / "state.sqlite", now=Clock()) as s:
        yield s


def run(store, *ads, complete=True, source="example"):
    rid = store.start_run(source)
    changes = [store.record(rid, a) for a in ads]
    return changes, store.finish_run(rid, complete=complete)


def test_new_unchanged_price_and_other_changes(store):
    changes, summary = run(store, ad("1", rent=1500), ad("2", rent=1800))
    assert [c.kind for c in changes] == [ChangeKind.NEW, ChangeKind.NEW]
    assert summary.counts["new"] == 2 and summary.complete is True

    changes, summary = run(
        store, ad("1", rent=1400), ad("2", rent=1800, description="Sunny, 3rd floor")
    )
    assert changes[0].kind is ChangeKind.PRICE_CHANGED
    assert changes[0].previous_prices["rent"] == 1500
    assert changes[1].kind is ChangeKind.CHANGED

    changes, _ = run(store, ad("1", rent=1400), ad("2", rent=1800, description="Sunny, 3rd floor"))
    assert [c.kind for c in changes] == [ChangeKind.UNCHANGED, ChangeKind.UNCHANGED]


def test_missing_price_appearing_is_a_price_change(store):
    run(store, ad("1", rent=1500))
    changes, _ = run(store, ad("1", rent=1500, condo_fee=300))
    assert changes[0].kind is ChangeKind.PRICE_CHANGED
    assert changes[0].previous_prices["condo_fee"] is None


def test_only_a_complete_run_marks_listings_as_gone(store):
    run(store, ad("1"), ad("2"))
    _, partial = run(store, ad("1"), complete=False)
    assert partial.gone == () and store.status("example:2") == "active"

    _, complete = run(store, ad("1"))
    assert complete.gone == ("example:2",) and complete.counts["gone"] == 1
    assert store.status("example:2") == "gone"
    assert [a.key for a in store.active()] == ["example:1"]

    changes, _ = run(store, ad("1"), ad("2"))
    assert changes[1].kind is ChangeKind.REAPPEARED
    assert store.status("example:2") == "active"


def test_gone_is_per_source(store):
    run(store, ad("1", source="a"), source="a")
    run(store, ad("9", source="b"), source="b")
    assert store.status("a:1") == "active"


def test_same_listing_twice_in_a_run_keeps_the_first_verdict(store):
    run(store, ad("1", rent=1500))
    rid = store.start_run("example")
    first = store.record(rid, ad("1", rent=1400))
    second = store.record(rid, ad("1", rent=1400))
    summary = store.finish_run(rid, complete=True)
    assert first.kind is second.kind is ChangeKind.PRICE_CHANGED
    assert summary.counts["price_changed"] == 1


def test_price_history(store):
    for rent in (1500, 1500, 1400, 1400, 1450):
        run(store, ad("1", rent=rent))
    history = store.price_history("example:1")
    assert [h[1]["rent"] for h in history] == [1500, 1400, 1450]


def test_run_rules(store):
    rid = store.start_run("example")
    with pytest.raises(StateError, match="recorded in a run of"):
        store.record(rid, ad("1", source="other"))
    store.finish_run(rid, complete=True)
    with pytest.raises(StateError, match="already finished"):
        store.record(rid, ad("1"))
    with pytest.raises(StateError, match="already finished"):
        store.finish_run(rid, complete=True)
    with pytest.raises(StateError, match="does not exist"):
        store.record(999, ad("1"))
    with pytest.raises(StateError, match="invalid source"):
        store.start_run("a:b")


def test_unfinished_run_is_listed(store):
    store.start_run("example")
    assert store.runs()[0].finished_at is None


def test_state_survives_reopening(tmp_path):
    path = tmp_path / "state.sqlite"
    with StateStore(path, now=Clock()) as s:
        run(s, ad("1", rent=1500, bedrooms=2))
    with StateStore(path, now=Clock()) as s:
        assert s.get("example:1") == ad("1", rent=1500, bedrooms=2)
        assert len(s.runs()) == 1


def test_newer_or_foreign_database_is_refused(tmp_path):
    path = tmp_path / "state.sqlite"
    with StateStore(path):
        pass
    db = sqlite3.connect(path)
    db.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with pytest.raises(StateError, match="newer House Hunter"):
        StateStore(path)

    other = tmp_path / "other.sqlite"
    db = sqlite3.connect(other)
    db.execute("CREATE TABLE t (x)")
    db.commit()
    db.close()
    with pytest.raises(StateError, match="not a House Hunter state database"):
        StateStore(other)


def test_naive_clock_is_refused(tmp_path):
    with StateStore(tmp_path / "s.sqlite", now=lambda: datetime(2026, 1, 1)) as s:
        with pytest.raises(StateError, match="timezone-aware"):
            s.start_run("example")


def test_corrupt_file_is_a_state_error(tmp_path):
    path = tmp_path / "state.sqlite"
    path.write_bytes(b"not a database at all, just text" * 10)
    with pytest.raises(StateError, match="not a usable state database"):
        StateStore(path)


# -- regressions from the stage 1 review ----------------------------------------


def test_complete_run_that_saw_nothing_marks_nothing_gone(store):
    run(store, ad("1"), ad("2"))
    _, summary = run(store)  # e.g. a changed page layout returned no listing
    assert summary.gone == () and summary.complete is True
    assert "nothing marked gone" in summary.note
    assert store.count("active") == 2


def test_database_with_only_meta_is_refused(tmp_path):
    path = tmp_path / "state.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    db.commit()
    db.close()
    with pytest.raises(StateError, match="missing tables"):
        StateStore(path)


def test_parent_that_is_a_file_is_a_state_error(tmp_path):
    (tmp_path / "file").write_text("x")
    with pytest.raises(StateError, match="cannot open"):
        StateStore(tmp_path / "file" / "state.sqlite")


def test_damaged_rows_are_state_errors(tmp_path):
    path = tmp_path / "state.sqlite"
    with StateStore(path, now=Clock()) as s:
        run(s, ad("1"))
    db = sqlite3.connect(path)
    db.execute("UPDATE runs SET counts = '{bad'")
    db.execute("UPDATE listings SET data = '[1]'")
    db.commit()
    db.close()
    with StateStore(path, now=Clock()) as s:
        with pytest.raises(StateError, match="run summary"):
            s.runs()
        with pytest.raises(StateError, match="invalid listing"):
            s.get("example:1")
        with pytest.raises(StateError, match="invalid listing"):
            s.record(s.start_run("example"), ad("1"))


def test_schema_is_created_in_one_transaction(tmp_path):
    from househunter import state as st

    assert st._SCHEMA.lstrip().startswith("BEGIN;")
    assert st._SCHEMA.rstrip().endswith("COMMIT;")
    assert "schema_version" in st._SCHEMA


# --- search mode and price references (schema 6) ----------------------------------


def test_a_database_holds_one_search_mode(tmp_path):
    with StateStore(tmp_path / "s.sqlite", now=Clock()) as store:
        store.claim_mode("buy")
        store.claim_mode("buy")  # the same mode again is fine
        with pytest.raises(StateError) as exc:
            store.claim_mode("rent")
    assert str(exc.value) == (
        "this data_dir holds a buy search; use another data_dir for a rent search"
    )


def test_an_existing_database_without_the_key_belongs_to_its_listings(tmp_path):
    path = tmp_path / "s.sqlite"
    with StateStore(path, now=Clock()) as store:
        run(store, ad("1", rent=1500))
    with StateStore(path, now=Clock()) as store:
        assert store.get("example:1").rent is not None
        with pytest.raises(StateError, match="holds a rent search"):
            store.claim_mode("buy")
        store.claim_mode("rent")
    db = sqlite3.connect(path)
    (value,) = db.execute("SELECT value FROM meta WHERE key = 'search_mode'").fetchone()
    db.close()
    assert value == "rent"


def test_schema_5_database_is_upgraded_and_keeps_its_data(tmp_path):
    path = tmp_path / "s.sqlite"
    with StateStore(path, now=Clock()) as store:
        run(store, ad("1", rent=1500))
    db = sqlite3.connect(path)
    db.execute("DROP TABLE price_references")
    db.execute("DROP TABLE transit")
    db.execute("ALTER TABLE locations DROP COLUMN basis")
    db.execute("ALTER TABLE flood DROP COLUMN basis")
    db.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with StateStore(path, now=Clock()) as store:
        assert store.get("example:1").rent == 1500  # data kept
        store.replace_price_references(
            [
                {
                    "neighborhood_key": "bomfim",
                    "name": "Bom Fim",
                    "price_per_m2": 8000.0,
                    "samples": 5,
                    "low": 7000.0,
                    "high": 9000.0,
                }
            ]
        )
    db = sqlite3.connect(path)
    (version,) = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    db.close()
    assert version == str(SCHEMA_VERSION)


def test_price_references_are_replaced_as_a_whole(tmp_path):
    row = lambda key, price: {  # noqa: E731
        "neighborhood_key": key,
        "name": key.title(),
        "price_per_m2": price,
        "samples": 5,
        "low": price - 500,
        "high": price + 500,
    }
    with StateStore(tmp_path / "s.sqlite", now=Clock()) as store:
        store.replace_price_references([row("bomfim", 8000.0), row("auxiliadora", 7000.0)])
        store.replace_price_references([row("bomfim", 8200.0)])
        refs = store.price_references()
    assert list(refs) == ["bomfim"]
    assert refs["bomfim"]["price_per_m2"] == 8200.0
    assert refs["bomfim"]["computed_at"]


@pytest.fixture
def seen(store):
    """The store with one listing, example:1."""
    store.record(store.start_run("example"), ad())
    return store


def test_another_point_clears_the_flood_distances_of_the_old_one(seen):
    seen.save_location("example:1", -30.03, -51.22, "Centro")
    seen.save_flood("example:1", {"observed": 400.0})
    seen.save_location("example:1", -30.03, -51.22, "Centro", basis="another file")
    assert seen.flood("example:1") == {"observed": 400.0}
    seen.save_location("example:1", -30.03, -51.23, "Centro")
    assert seen.flood("example:1") == {}


def test_what_is_saved_together_is_all_kept_or_all_dropped(seen):
    with pytest.raises(RuntimeError), seen.together():
        seen.save_location("example:1", -30.03, -51.22, "Centro")
        seen.save_flood("example:1", {"observed": 400.0})
        raise RuntimeError
    assert seen.location("example:1") is None and seen.flood("example:1") == {}
    with pytest.raises(RuntimeError), seen.together():
        with seen.together():
            seen.save_location("example:1", -30.03, -51.22, "Centro")
        seen.save_flood("example:1", {"observed": 400.0})
        raise RuntimeError
    assert seen.location("example:1") is None and seen.flood("example:1") == {}
    with seen.together():
        seen.save_location("example:1", -30.03, -51.22, "Centro")
        seen.save_flood("example:1", {"observed": 400.0})
    # Another connection sees them, and later writes are on their own again.
    seen.save_flood("example:1", {"observed": 300.0})
    with StateStore(seen.path) as other:
        assert other.location("example:1")["neighborhood"] == "Centro"
        assert other.flood("example:1") == {"observed": 300.0}


def test_only_distances_with_the_same_basis_are_reused(seen):
    seen.save_flood("example:1", {"observed": 400.0})  # as saved before schema 8
    assert seen.flood_from("example:1", {"observed": ""}) == {}
    seen.save_flood("example:1", {"observed": 400.0, "simulated": None}, {"observed": "a"})
    assert seen.flood_from("example:1", {"observed": "a", "simulated": "a"}) == {"observed": 400.0}
    assert seen.flood_from("example:1", {"observed": "b"}) == {}


def test_schema_7_database_is_upgraded_and_keeps_its_places(tmp_path):
    path = tmp_path / "s.sqlite"
    with StateStore(path, now=Clock()) as store:
        run(store, ad("1", rent=1500))
        store.save_location("example:1", -30.03, -51.22, "Centro")
        store.save_flood("example:1", {"observed": 400.0})
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE locations DROP COLUMN basis")
    db.execute("ALTER TABLE flood DROP COLUMN basis")
    db.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    with StateStore(path, now=Clock()) as store:
        assert store.location("example:1")["neighborhood"] == "Centro"
        assert store.location("example:1")["basis"] == ""
        assert store.flood("example:1") == {"observed": 400.0}
