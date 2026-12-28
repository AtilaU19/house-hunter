"""The transit step and what a direct line changes in the score.

The invented feed of test_transit is moved to the example region: five stops
500 m apart going north from a home; one line runs from S0 to S4 in 20 minutes.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from test_scoring import CENTER, at_km, make
from test_transit import build, line_1

from househunter.config import ConfigError, Place, TransitSource, load_config
from househunter.http import FetchError
from househunter.layers import LayerError
from househunter.models import Listing
from househunter.rank import rank, run_score
from househunter.scoring import DirectLine, evaluate
from househunter.sheet import build_rows
from househunter.state import StateStore
from househunter.transit_step import local_file, run_transit

ROOT = Path(__file__).resolve().parents[1]
STEP = 0.0045  # degrees of latitude, about 500 m
LAT, LON = -30.05, -51.20  # stop S0
STOPS = [
    {"stop_id": f"S{k}", "stop_name": f"Stop {k}", "stop_lat": LAT + k * STEP, "stop_lon": LON}
    for k in range(5)
]
OFFICE = Place("Office", LAT + 4 * STEP, LON, max_walk_to_stop_m=600)


class FakeClient:
    def __init__(self, content: bytes | None):
        self.content, self.calls = content, []

    def download(self, url, dest, **_):
        self.calls.append(url)
        if self.content is None:
            raise FetchError("the site did not answer")
        dest.parent.mkdir(parents=True, exist_ok=True)  # as the real client does
        dest.write_bytes(self.content)
        return dest


def config(tmp_path, *places: Place, transit: bool = True):
    base = load_config(ROOT / "config" / "example.yaml")
    source = TransitSource("CC BY", "https://city.example/feeds/lines.zip") if transit else None
    return replace(
        base,
        region=replace(base.region, transit=source),
        places=places or (OFFICE,),
        data_dir=tmp_path / "data",
        flood_enabled=False,
    )


def feed_bytes(tmp_path) -> bytes:
    return build(tmp_path, [line_1()], stops=STOPS).read_bytes()


def store_with(tmp_path, **points) -> StateStore:
    store = StateStore(tmp_path / "s.sqlite")
    run = store.start_run("guarida")
    for sid, (lat, lon) in points.items():
        url = f"https://example.org/{sid}"
        store.record(run, Listing("guarida", sid, url, rent=1500.0, lat=lat, lon=lon))
    store.finish_run(run, complete=True)
    return store


# --- the step -----------------------------------------------------------------------


def test_stores_the_line_the_absence_of_one_and_nothing_without_coordinates(tmp_path):
    cfg = config(tmp_path)
    client = FakeClient(feed_bytes(tmp_path))
    points = dict(near=(LAT, LON), far=(LAT, LON + 0.05), unknown=(None, None))
    with store_with(tmp_path, **points) as store:
        lines: list[str] = []
        outcome = run_transit(cfg, client=client, store=store, report=lines.append)
        near = store.transit("guarida:near")["Office"]["option"]
        assert (near["route"], near["stop"], near["ride_min"]) == ("R1", "Stop 0", 20)
        assert store.transit("guarida:far")["Office"]["option"] is None
        assert store.transit("guarida:unknown") == {}
        assert (outcome.listings, outcome.measured) == (3, 2)
        run_transit(cfg, client=client, store=store, report=lines.append)
    assert client.calls == ["https://city.example/feeds/lines.zip"]  # downloaded once
    assert local_file(cfg, client.calls[0]).name == "porto_alegre-transit-lines.zip"


def test_no_place_asks_or_no_schedule_needs_no_download(tmp_path):
    client = FakeClient(None)
    lines: list[str] = []
    straight = replace(OFFICE, max_walk_to_stop_m=None, max_straight_km=2.0)
    run_transit(config(tmp_path, straight), client=client, report=lines.append)
    run_transit(config(tmp_path, transit=False), client=client, report=lines.append)
    assert client.calls == []
    assert "no place asks for transit" in lines[0]
    assert "has no transit data" in lines[1] and "Office is to confirm" in lines[1]


def test_a_file_that_is_not_a_schedule_is_refused_and_not_kept(tmp_path):
    cfg = config(tmp_path)
    with store_with(tmp_path, near=(LAT, LON)) as store:
        with pytest.raises(LayerError):
            run_transit(cfg, client=FakeClient(b"<html>"), store=store, report=str)
    assert not local_file(cfg, cfg.region.transit.url).exists()


def test_a_line_computed_for_another_place_or_home_is_not_used(tmp_path):
    cfg = config(tmp_path)
    client = FakeClient(feed_bytes(tmp_path))
    with store_with(tmp_path, near=(LAT, LON)) as store:
        run_transit(cfg, client=client, store=store, report=str)
        assert rank(cfg, store)[0][0].result.transit["Office"].route == "R1"
        moved = replace(cfg, places=(replace(OFFICE, max_walk_to_stop_m=700),))
        (result,) = [r.result for r in rank(moved, store)[0]]
        assert result.transit == {}
        assert "access to Office (transit not evaluated)" in result.to_confirm


def test_a_region_that_lost_its_schedule_uses_no_stored_line(tmp_path):
    cfg = config(tmp_path)
    client = FakeClient(feed_bytes(tmp_path))
    with store_with(tmp_path, near=(LAT, LON)) as store:
        run_transit(cfg, client=client, store=store, report=str)
        (result,) = [r.result for r in rank(config(tmp_path, transit=False), store)[0]]
    assert result.transit == {}
    assert "access to Office (transit not evaluated)" in result.to_confirm


def test_the_sheet_shows_the_line_in_each_language(tmp_path):
    cfg = config(tmp_path)
    client = FakeClient(feed_bytes(tmp_path))
    points = dict(near=(LAT, LON), far=(LAT, LON + 0.05))
    with store_with(tmp_path, **points) as store:
        run_transit(cfg, client=client, store=store, report=str)
        run_score(cfg, store=store, report=str)
        cells = {}
        for language in ("en", "pt-BR"):
            out = replace(cfg, output=replace(cfg.output, language=language))
            cells[language] = {r["id"]: r for r in build_rows(out, store)}
    near, far = cells["en"].values()
    if near["transit"] == "Office: no direct line":
        near, far = far, near
    assert near["transit"].startswith("Office: R1, ~") and "m to Stop 0)" in near["transit"]
    assert far["transit"] == "Office: no direct line"
    assert "no direct line to Office" in far["failures"]
    texts = " | ".join(f"{r['transit']} {r['failures']}" for r in cells["pt-BR"].values())
    assert "m até Stop 0)" in texts and "sem linha direta até Office" in texts


# --- filter and points ----------------------------------------------------------------


def judged(tmp_path, km: float, place: Place, **transit):
    cfg = replace(config(tmp_path, place), weights={"access": 100.0})
    lat, lon = at_km(km)
    return evaluate(make(lat=lat, lon=lon, transit=transit), cfg)


def line(minutes: int) -> DirectLine:
    return DirectLine(route="R1", stop="Stop 0", walk_m=200, total_min=minutes)


HUB = Place("Hub", CENTER[0], CENTER[1], max_straight_km=2.0, max_walk_to_stop_m=750)


def test_near_enough_needs_no_line(tmp_path):
    r = judged(tmp_path, 1.9, HUB, Hub=None)
    assert r.passes and r.score == 100.0


@pytest.mark.parametrize(("minutes", "score"), [(15, 100.0), (30, 50.0), (45, 0.0)])
def test_a_direct_line_passes_and_scores_by_its_minutes(tmp_path, minutes, score):
    r = judged(tmp_path, 10.0, HUB, Hub=line(minutes))
    assert r.passes and r.score == pytest.approx(score)


def test_no_direct_line_fails_and_not_evaluated_is_to_confirm(tmp_path):
    r = judged(tmp_path, 10.0, HUB, Hub=None)
    assert r.failures == ("no direct line to Hub",)
    r = judged(tmp_path, 10.0, HUB)
    assert r.passes and "access to Hub (transit not evaluated)" in r.to_confirm


def test_the_time_limit_is_inclusive(tmp_path):
    limited = replace(HUB, max_transit_minutes=40)
    assert judged(tmp_path, 10.0, limited, Hub=line(40)).passes
    r = judged(tmp_path, 10.0, limited, Hub=line(41))
    assert r.failures == ("direct line too slow to Hub",)


def test_beyond_the_distance_fails_when_transit_is_not_asked_for(tmp_path):
    walk_only = replace(HUB, max_walk_to_stop_m=None)
    assert judged(tmp_path, 2.1, walk_only).failures == ("too far from Hub",)


def test_with_only_a_line_asked_for_the_place_next_door_is_reached_on_foot(tmp_path):
    # 750 m of walk are 600 m in a straight line (detour 1.25).
    only_line = replace(HUB, max_straight_km=None)
    assert judged(tmp_path, 0.59, only_line, Hub=None).passes
    assert not judged(tmp_path, 0.61, only_line, Hub=None).passes


def test_an_optional_place_scores_and_never_fails(tmp_path):
    r = judged(tmp_path, 10.0, replace(HUB, required=False), Hub=None)
    assert r.passes and r.failures == () and r.score == 0.0


# --- configuration ----------------------------------------------------------------------


def test_place_rules_are_checked(tmp_path):
    import yaml

    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    center = data["places"][0]
    data["places"] = [
        {**center, "max_walk_to_stop_m": None},
        {"name": "B", "lat": center["lat"], "lon": center["lon"]},
    ]
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        load_config(path, ROOT / "config" / "regions")
    text = str(exc.value)
    assert "places[0].max_transit_minutes requires max_walk_to_stop_m" in text
    assert "places[1]: a required place needs max_straight_km or max_walk_to_stop_m" in text


@pytest.mark.parametrize("url", ["http://city.example/a.zip", "https://city.example/a.html"])
def test_the_schedule_address_must_be_an_https_zip(tmp_path, url):
    import yaml

    region = yaml.safe_load(
        (ROOT / "config" / "regions" / "porto_alegre.yaml").read_text(encoding="utf-8")
    )
    region["transit"]["url"] = url
    (tmp_path / "porto_alegre.yaml").write_text(yaml.safe_dump(region), encoding="utf-8")
    with pytest.raises(ConfigError, match="transit.url must be the https address"):
        load_config(ROOT / "config" / "example.yaml", tmp_path)
