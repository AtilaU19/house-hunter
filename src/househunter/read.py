"""The reading step (stage 3): read the page of each listing worth reading.

Only active listings are read, and only those that still pass the search's
filters with what is already known (a listing with too few bedrooms or over the
budget is not worth a request). The most promising come first (see
``priority.reading_order``). A listing is read once, and again after
``read.refresh_days``. Each site stops at its first block, at the request cap or
after ``read.max_pages_per_site`` page requests; what was not read waits for the
next run. Listing pages are never cached: they can carry the agent's contacts.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from househunter.collectors import collector_for
from househunter.collectors.base import APPROXIMATE_KEY, CollectorError
from househunter.config import Config
from househunter.features import extract
from househunter.http import (
    Blocked,
    BudgetExhausted,
    Disallowed,
    PoliteClient,
    client_from_config,
)
from househunter.models import PRICE_FIELDS, Listing
from househunter.state import StateStore

# A site whose pages keep failing for other reasons is left for the next run.
MAX_ERRORS_IN_A_ROW = 5

# Contacts written inside listing texts (the agent's e-mail or phone) are not
# stored. Names cannot be told apart from other words and stay.
CONTACT_MASK = "[contact removed]"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(
    r"(?<!\d)(?:\+?55[\s.-]?)?(?:\(?\d{2}\)?[\s.-]?)?(?:9[\s.]?)?\d{4}[\s.-]?\d{4}(?!\d)"
)


def without_contacts(text: str | None) -> str | None:
    """The text with e-mail addresses and phone numbers masked."""
    if not text:
        return text
    return _PHONE.sub(CONTACT_MASK, _EMAIL.sub(CONTACT_MASK, text))


@dataclass
class ReadOutcome:
    source: str
    read: int = 0
    removed: int = 0
    filtered: int = 0
    errors: int = 0
    left: int = 0
    stopped: str = ""

    def message(self) -> str:
        text = (
            f"{self.source}: read {self.read}, no longer offered {self.removed}, "
            f"outside the filters {self.filtered}, errors {self.errors}, "
            f"left for the next run {self.left}"
        )
        return text + (f" (stopped: {self.stopped})" if self.stopped else "")


def outside_filters(listing: Listing, cfg: Config) -> str | None:
    """Why the search results already rule a listing out, or None. Only stated
    values count: a missing value never rules a listing out."""
    f = cfg.filters
    if listing.bedrooms is not None and listing.bedrooms < f.min_bedrooms:
        return "bedrooms"
    if listing.property_type is not None and listing.property_type not in f.property_types:
        return "property type"
    if cfg.mode == "rent":
        if f.max_monthly_total is not None and listing.rent is not None:
            if listing.rent > f.max_monthly_total:
                return "rent above the budget"
    else:
        tops = [p for p in (f.max_price, f.max_price_with_parking) if p is not None]
        if tops and listing.sale_price is not None and listing.sale_price > max(tops):
            return "price above the budget"
    return None


# Where a listing's coordinates fell outside the region (kept for the record).
OUTSIDE_KEY = "coordinates_outside_region"


def within_region(listing: Listing, bbox: tuple[float, float, float, float]) -> Listing:
    """The listing with coordinates outside the region's bounding box removed:
    sites put a default point (another state, the country's center) on
    listings they cannot place, and such a point must not become a
    neighborhood, a flood distance or a map marker. The original pair is kept
    in ``extra``."""
    if listing.lat is None or listing.lon is None:
        return listing
    south, west, north, east = bbox
    if south <= listing.lat <= north and west <= listing.lon <= east:
        return listing
    extra = {**listing.extra, OUTSIDE_KEY: [listing.lat, listing.lon]}
    return replace(listing, lat=None, lon=None, extra=extra)


def measured(listing: Listing, location: dict[str, Any] | None) -> bool:
    """Whether a stored location (and the flood distances measured with it) was
    computed for the listing's current coordinates. Anything stored for other
    coordinates (an older version, a point since dropped) is not used."""
    if not location or listing.lat is None or listing.lon is None:
        return False
    lat, lon = location.get("lat"), location.get("lon")
    if lat is None or lon is None:
        return False
    return abs(lat - listing.lat) < 1e-7 and abs(lon - listing.lon) < 1e-7


def current(
    listing: Listing,
    details: dict[str, Any] | None,
    region_bbox: tuple[float, float, float, float],
) -> Listing:
    """The listing with its page filling the gaps of the search results. The
    search results are read on every collection, the page only every
    ``read.refresh_days``, so a value in the results wins (a newer price), and
    the page supplies what the results do not say. A page that said the
    listing was removed is ignored (the listing is active again)."""
    page = details.get("page_listing") if details and not details.get("removed") else None
    listing = within_region(listing, region_bbox)
    page = within_region(page, region_bbox) if page is not None else None
    if page is None:
        return listing
    if page.extra.get(APPROXIMATE_KEY) and listing.lat is not None:
        # The page says its map point is the area, not the building: the
        # point in the search results is the same one, so neither is used.
        listing = replace(
            listing, lat=None, lon=None, extra={**listing.extra, APPROXIMATE_KEY: True}
        )
    changes = {
        name: getattr(page, name)
        for name in (
            *PRICE_FIELDS,
            "title",
            "property_type",
            "area_m2",
            "bedrooms",
            "bathrooms",
            "parking_spaces",
            "street",
            "number",
            "neighborhood",
            "city",
            "photo_url",
        )
        if getattr(listing, name) is None and getattr(page, name) is not None
    }
    # An ad is for rent or for sale: a page never adds the other kind of price.
    if listing.sale_price is not None:
        changes.pop("rent", None)
    if listing.rent is not None:
        changes.pop("sale_price", None)
    if (
        listing.lat is None
        and not page.extra.get(APPROXIMATE_KEY)
        and page.lat is not None
        and page.lon is not None
    ):
        changes.update(lat=page.lat, lon=page.lon)
    return replace(listing, **changes)


def run_read(
    cfg: Config,
    *,
    sources: list[str] | None = None,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    report: Callable[[str], None] = print,
) -> list[ReadOutcome]:
    chosen = list(dict.fromkeys(sources or cfg.sources))
    unknown = [s for s in chosen if s not in cfg.sources]
    if unknown:
        raise ValueError(f"not in the configuration's sources: {', '.join(unknown)}")
    client = client or client_from_config(cfg)
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    cutoff = (now() - timedelta(days=cfg.read_refresh_days)).astimezone(timezone.utc)
    outcomes: list[ReadOutcome] = []
    try:
        store.claim_mode(cfg.mode)
        for source in chosen:
            outcome = ReadOutcome(source)
            try:
                collector = collector_for(source, cfg.region.source_settings.get(source, {}))
            except CollectorError as exc:
                collector, outcome.stopped = None, str(exc)
            if collector is None or not hasattr(collector, "read"):
                outcome.stopped = outcome.stopped or "no reader for this site yet"
                report(outcome.message())
                outcomes.append(outcome)
                continue
            keys = store.keys_to_read(source, cutoff.isoformat(timespec="seconds"))
            # Imported here: priority uses rank, and rank imports this module.
            from househunter.priority import reading_order

            worth, excluded = reading_order(cfg, store, keys)
            outcome.filtered += len(excluded)
            in_a_row = 0

            def still_to_read(rest: list[str]) -> int:
                """Listings not attempted in this run that still fit the search."""
                return sum(
                    1
                    for k in rest
                    if (other := store.get(k)) is not None and not outside_filters(other, cfg)
                )

            for position, key in enumerate(worth):
                listing = store.get(key)
                if listing is None:
                    continue
                if outside_filters(listing, cfg):
                    outcome.filtered += 1
                    continue
                attempted = outcome.read + outcome.removed + outcome.errors
                if attempted >= cfg.read_max_pages_per_site:
                    outcome.stopped = (
                        f"page limit of {cfg.read_max_pages_per_site} reached "
                        "(read.max_pages_per_site)"
                    )
                    outcome.left = still_to_read(worth[position:])
                    break
                try:
                    page = collector.read(client, listing)
                    if not page.removed and page.page_code != listing.source_id:
                        # A page of another listing (or one that does not say
                        # which): nothing on it is recorded for this one.
                        raise CollectorError(f"the page of {key} shows listing {page.page_code!r}")
                except Disallowed as exc:
                    if exc.site_wide:
                        outcome.stopped = str(exc)
                        outcome.left = still_to_read(worth[position:])
                        break
                    outcome.errors += 1  # only this URL is disallowed: skip it
                    continue
                except (Blocked, BudgetExhausted) as exc:
                    outcome.stopped = str(exc)
                    outcome.left = still_to_read(worth[position:])
                    break
                except Exception as exc:  # noqa: BLE001 - one bad page must not stop the run
                    outcome.errors += 1
                    in_a_row += 1
                    if in_a_row >= MAX_ERRORS_IN_A_ROW:
                        outcome.stopped = (
                            f"{in_a_row} errors in a row, last: {type(exc).__name__}: {exc}"
                        )
                        outcome.left = still_to_read(worth[position + 1 :])
                        break
                    continue
                in_a_row = 0
                description = without_contacts(page.description)
                features = extract(description, page.site_features)
                page_listing = page.listing
                if page_listing is not None:
                    page_listing = within_region(page_listing, cfg.region.bbox)
                store.save_details(
                    key,
                    removed=page.removed,
                    description=description,
                    site_features=page.site_features,
                    features=asdict(features),
                    page_listing=page_listing,
                )
                if page.removed:
                    outcome.removed += 1
                else:
                    outcome.read += 1
            report(outcome.message())
            outcomes.append(outcome)
    finally:
        if own_store:
            store.close()
    return outcomes
