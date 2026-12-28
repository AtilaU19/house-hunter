"""Which listing sites serve a city: one search page asked of each site.

Every collector knows how its site writes a city in its search addresses. The
page of a city the site does not serve can be an error, an empty page or the
listings of another city, so a site counts only when most of the listings it
shows are in the city asked for.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from househunter.collectors import COLLECTORS, Search
from househunter.collectors.base import slug
from househunter.http import PoliteClient
from househunter.models import Listing
from househunter.places import name_key

# robots.txt and one search page. A collector stops by itself at the cap.
REQUESTS_PER_SITE = 2


def in_city(listing: Listing, city: str) -> bool:
    """Whether the listing says it is in the city: its city field, else its address."""
    if listing.city:
        return name_key(listing.city) == name_key(city)
    return re.search(rf"[-/]{re.escape(slug(city))}(?:[-_/]|$)", listing.url or "") is not None


def find_sources(
    city: str,
    uf: str,
    *,
    new_client: Callable[[], PoliteClient],
    report: Callable[[str], None] = print,
) -> dict[str, dict[str, str]]:
    """Source -> settings of each site that shows homes for rent in the city (for
    sale, when that is all it does). ``new_client`` gives a client capped at
    REQUESTS_PER_SITE. A site that blocks or fails is left out and reported,
    never tried again."""
    found: dict[str, dict[str, str]] = {}
    for source, kind in COLLECTORS.items():
        settings = {"location": kind.city_location(slug(city), uf.lower())}
        search = Search(
            mode="rent" if "rent" in kind.modes else kind.modes[0],
            max_price=None,
            min_bedrooms=1,
            property_types=("apartment",),
            settings=settings,
        )
        try:
            result = kind().collect(new_client(), search)
        except Exception as exc:  # noqa: BLE001 - one site must not stop the others
            report(f"{source}: not checked ({type(exc).__name__}: {exc})")
            continue
        here = sum(in_city(listing, city) for listing in result.listings)
        if here and here * 2 >= len(result.listings):
            found[source] = settings
            report(f"{source}: has listings in {city}")
        elif result.listings:
            report(f"{source}: answers with listings of other cities; left out")
        else:
            report(f"{source}: no listing in {city} ({result.note or 'empty page'}); left out")
    return found
