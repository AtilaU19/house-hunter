"""The transit step: the direct line from each listing to the places that ask for one.

A place asks for transit with ``max_walk_to_stop_m``. The schedule is the
region's GTFS file (``transit`` in the region file), downloaded into the layers
folder and refreshed like the sales files. For each listing with coordinates
the quickest line with no transfer is stored, or the fact that there is none.
Listings without coordinates get nothing: their access stays to confirm.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from househunter.config import Config
from househunter.http import PoliteClient, client_from_config
from househunter.layers import LayerError
from househunter.places import layers_dir
from househunter.read import current
from househunter.refresh import fetch
from househunter.state import StateStore
from househunter.transit import Feed, TransitError


@dataclass(frozen=True)
class TransitOutcome:
    places: int
    listings: int
    measured: int

    def message(self) -> str:
        return (
            f"direct lines to {self.places} place(s) looked up for {self.measured} of "
            f"{self.listings} active listings; {self.listings - self.measured} without coordinates"
        )


def local_file(cfg: Config, url: str) -> Path:
    """<region id>-transit-<last part of the URL path>, in the layers folder."""
    return layers_dir(cfg) / f"{cfg.region.id}-transit-{urlsplit(url).path.rsplit('/', 1)[-1]}"


def _load(path: Path) -> Feed:
    try:
        return Feed.load(path)
    except TransitError as exc:
        raise LayerError(str(exc)) from exc


def run_transit(
    cfg: Config,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
    today: date | None = None,
) -> TransitOutcome:
    places = [p for p in cfg.places if p.max_walk_to_stop_m is not None]
    source = cfg.region.transit
    if not places:
        report("no place asks for transit (max_walk_to_stop_m): direct lines not looked up")
        return TransitOutcome(0, 0, 0)
    if source is None:
        report(
            f"region {cfg.region.id} has no transit data: access by transit to "
            f"{', '.join(p.name for p in places)} is to confirm"
        )
        return TransitOutcome(0, 0, 0)
    path = local_file(cfg, source.url)
    fetch(source.url, path, client or client_from_config(cfg), report, _load, today or date.today())
    try:
        feed = _load(path)
    except LayerError as exc:
        raise LayerError(f"{exc} (delete {path} to download it again)") from exc
    access = {p.name: feed.to_place(p.lat, p.lon, p.max_walk_to_stop_m) for p in places}
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    measured = 0
    try:
        store.claim_mode(cfg.mode)
        listings = store.active()
        rows: dict[str, dict[str, dict]] = {}
        for listing in listings:
            here = current(listing, store.details(listing.key), cfg.region.bbox)
            if here.lat is None or here.lon is None:
                continue
            measured += 1
            rows[listing.key] = {}
            for p in places:
                found = access[p.name].options(here.lat, here.lon, p.max_walk_to_stop_m, limit=1)
                rows[listing.key][p.name] = {
                    # What it was computed for: a later change of any makes it stale.
                    "home": [here.lat, here.lon],
                    "place": [p.lat, p.lon, p.max_walk_to_stop_m],
                    "option": asdict(found[0]) if found else None,
                }
        store.replace_transit(rows)
    finally:
        if own_store:
            store.close()
    outcome = TransitOutcome(len(places), len(listings), measured)
    report(outcome.message())
    return outcome
