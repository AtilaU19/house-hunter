"""The order in which the read step requests listing pages (stage 3).

A site's read step has a request cap, so the pages it can afford should be the
ones most likely to rank high. Each listing is evaluated with what is already
known (search results, the stored page, and the location and flood distance
when they were measured for the current coordinates). Listings whose stated
values break a filter are not requested at all; unknown values never exclude.
While its official neighborhood was not calculated, a listing is ordered by the
one its site states, which never excludes it: only the official one does.
A value known only from a page read long ago does not exclude either: reading
the page again is how a change in it is noticed.
Pure with respect to the network: it only reads the state.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from househunter.collectors.base import APPROXIMATE_KEY, UNCONFIRMED_KEY
from househunter.config import Config
from househunter.rank import candidate, direct_lines, evaluation, known
from househunter.read import measured, within_region
from househunter.scoring import ScoreResult, evaluate
from househunter.state import StateStore


def _price(cfg: Config, listing: Any, result: ScoreResult) -> float | None:
    """The monthly total in rent mode, the sale price in buy mode; None if unknown."""
    return result.monthly_total if cfg.mode == "rent" else listing.sale_price


def _fails_without_page(cfg: Config, store: StateStore, key: str, references: dict) -> bool:
    """Whether the search results alone (with the location and flood distance
    measured for their own coordinates) break a filter."""
    listing = store.get(key)
    if listing is None:
        return False
    listing = within_region(listing, cfg.region.bbox)
    page = (store.details(key) or {}).get("page_listing")
    doubtful = page is None and listing.extra.get(UNCONFIRMED_KEY)
    if doubtful or (page is not None and page.extra.get(APPROXIMATE_KEY)):
        # The page said, or may still say, that the map point is the area.
        listing = replace(listing, lat=None, lon=None)
    location = store.location(key)
    here = measured(listing, location)
    result = evaluate(
        candidate(
            listing,
            None,
            location if here else None,
            store.flood(key) if here else {},
            references,
            cfg.mode,
            direct_lines(cfg, store, listing),
        ),
        cfg,
    )
    return not result.passes


def reading_order(cfg: Config, store: StateStore, keys: list[str]) -> tuple[list[str], list[str]]:
    """(keys worth reading, best first; keys whose stated values break a filter).

    Order: listings never read before listings read before (stale), those whose
    old page or stated neighborhood breaks a filter last, then score descending,
    then price ascending with unknown prices last, then key.
    """
    data = known(cfg, store)
    worth: list[tuple[tuple, str]] = []
    excluded: list[str] = []
    for key in keys:
        if key not in data.listings:
            continue
        result = evaluation(cfg, store, data, key)
        read_before = data.details.get(key) is not None
        if not result.passes and _fails_without_page(cfg, store, key, data.references):
            excluded.append(key)
            continue
        result = evaluation(cfg, store, data, key, trust_site=True)
        price = _price(cfg, data.listings[key], result)
        order = (
            read_before,  # False (never read) sorts first
            not result.passes,
            -result.score,
            price is None,
            price if price is not None else math.inf,
            key,
        )
        worth.append((order, key))
    worth.sort()
    return [key for _, key in worth], excluded
