"""The dedup step (stage 4): find which active listings are the same property.

Each listing is taken as its page described it when it was read (stage 3),
with the search results for whatever the page did not say. The groups replace
the previous ones as a whole; the listings themselves are not changed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from househunter.config import Config
from househunter.dedup import Item, group
from househunter.read import current
from househunter.state import StateStore


@dataclass(frozen=True)
class DedupOutcome:
    listings: int
    properties: int
    joined: int  # properties seen on more than one listing
    shared_buildings: int  # buildings holding more than one property

    def message(self) -> str:
        return (
            f"{self.listings} active listings are {self.properties} properties "
            f"({self.joined} listed more than once; "
            f"{self.shared_buildings} buildings with more than one property)"
        )


def run_dedup(
    cfg: Config, *, store: StateStore | None = None, report: Callable[[str], None] = print
) -> DedupOutcome:
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    try:
        items = []
        for listing in store.active():
            details = store.details(listing.key)
            items.append(
                Item(
                    current(listing, details, cfg.region.bbox),
                    details["description"] if details else None,
                )
            )
        groups = group(items)
        store.replace_groups([(g.keys, g.building, g.reasons) for g in groups])
        per_building: dict[str, int] = {}
        for g in groups:
            per_building[g.building] = per_building.get(g.building, 0) + 1
        outcome = DedupOutcome(
            listings=len(items),
            properties=len(groups),
            joined=sum(1 for g in groups if len(g.keys) > 1),
            shared_buildings=sum(1 for n in per_building.values() if n > 1),
        )
        report(outcome.message())
        return outcome
    finally:
        if own_store:
            store.close()
