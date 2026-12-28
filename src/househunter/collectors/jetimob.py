"""Sites built on the Jetimob platform: rent search results and listing pages.

Many agencies run their site on this platform, so one collector serves all of
them. Each one is a source in the region file with ``platform: jetimob`` and
its address, state and city as the site writes them in its search paths::

    source_settings:
      some_agency: {platform: jetimob, base_url: "https://www.example.com.br",
                    state: rio-grande-do-sul, city: porto-alegre}

Search pages are ``/alugar/<state>/<city>`` and ``?pagina=N`` (8 listings per
page). The page data streamed by Next.js holds the search state: the number of
results (``totalItems``) and the listings, with prices **in cents**. A listing
page holds the full listing: description, condominium fee and property tax
(monthly), features, and whether the map shows an approximate location.

The page data also holds the agency's phone numbers and the agent in charge.
Those fields are never read or stored.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from househunter.collectors.base import (
    APPROXIMATE_KEY,
    MIN_STATED_FEE,
    RESULT_ERRORS,
    UNCONFIRMED_KEY,
    CollectorError,
    CollectResult,
    ListingPage,
    Search,
    completeness,
    coordinates,
    count,
    floor_area,
    items,
    mapping,
    property_type,
    text,
)
from househunter.collectors.sitemap import page_urls
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

PLATFORM = "jetimob"
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.DOTALL)
_SEARCH_STATE = re.compile(r'\{"totalItems"\s*:\s*\d+\s*,\s*"items"\s*:\s*\[')
_REFERENCE = re.compile(r"^\$([0-9a-f]+)$")
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# A listing page's address: /imovel/<words>/<code>, the words saying what it is.
_LISTING_PATH = re.compile(r"^/imovel/([a-z0-9-]+)/([A-Za-z0-9-]+)/?$")
_SLUG_TYPE = re.compile(r"^(.+?)-(?:com|para|a)-")
_SLUG_BEDROOMS = re.compile(r"-com-(\d+)-quartos?(?:-|$)")
RENT_CONTRACT = 2  # the platform's contract id for rent (1 is sale)
MAX_PAGES = 100
# Decoding attempts when looking for the listing object in a page: a cost cap.
_MAX_TRIES = 20000
_MAX_ROWS = 100_000


def _flight_text(html: str) -> str:
    parts = []
    for chunk in _FLIGHT.findall(html):
        try:
            parts.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(parts)


def cents(value: Any) -> float | None:
    """A platform amount (whole cents) in reais. 0, a token amount and missing ->
    None: the platform writes 0 both for "none" and for "not filled in"."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value / 100 < MIN_STATED_FEE:
        return None
    return round(value / 100, 2)


def _amount(value: Any) -> float | None:
    """An amount object ({"currency": "R$", "value": cents}) or a bare amount."""
    if isinstance(value, dict):
        return cents(value.get("value"))
    return cents(value)


class Site:
    """One agency's site: where it is and how it writes the region."""

    def __init__(self, source: str, settings: dict[str, str]) -> None:
        self.source = source
        base = (settings.get("base_url") or "").rstrip("/")
        parts = urlsplit(base)
        if parts.scheme != "https" or not parts.hostname or parts.path or parts.query:
            raise CollectorError(f"{source}: base_url must be an https site address")
        self.base_url = base
        self.host = parts.hostname
        self.state = settings.get("state") or ""
        self.city = settings.get("city") or ""
        for key in ("state", "city"):
            if not _SLUG.match(getattr(self, key)):
                raise CollectorError(f"{source}: '{key}' must be the site's path word")

    def search_url(self, page: int) -> str:
        path = f"/alugar/{quote(self.state)}/{quote(self.city)}"
        # From page 2 the site uses this exact form (other forms redirect to it).
        return self.base_url + path + (f"?pagina={page}&transacao=alugar" if page > 1 else "")

    def own(self, url: str) -> str:
        """An absolute URL on this site; a link to another host is refused."""
        absolute = urljoin(self.base_url + "/", url)
        parts = urlsplit(absolute)
        if parts.scheme != "https" or parts.hostname != self.host:
            raise CollectorError(f"a link outside {self.host}: {url}")
        return absolute


def parse_search_page(html: str, site: Site) -> tuple[int | None, list[Listing], list[str]]:
    """(total results, listings on this page, problems with single results)."""
    flight = _flight_text(html)
    match = _SEARCH_STATE.search(flight)
    if not match:
        raise CollectorError("no search results in the page data")
    try:
        state, _ = json.JSONDecoder().raw_decode(flight, match.start())
    except (ValueError, RecursionError) as exc:
        raise CollectorError("the search results could not be decoded") from exc
    total = state.get("totalItems")
    listings, problems = [], []
    for item in items(state.get("items")):
        try:
            listing = from_item(mapping(item), site)
            if listing.lat is not None:
                listing = replace(listing, extra={**listing.extra, UNCONFIRMED_KEY: True})
            listings.append(listing)
        except RESULT_ERRORS as exc:
            problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
    return (total if isinstance(total, int) and total >= 0 else None), listings, problems


def _area(item: dict[str, Any]) -> float | None:
    # Private area first; the total area includes the building's common parts.
    for key in ("privateArea", "usefulArea"):
        value = floor_area(mapping(item.get(key)).get("value"))
        if value:
            return value
    return None


def from_sitemap(url: str, site: Site) -> Listing | None:
    """A rental of the site's city, from its address alone ("apartamento-com-
    2-quartos-para-alugar-...-em-<city>/<code>"); None for any other page.
    Prices, area and the map point come from the listing page (read step)."""
    try:
        own = site.own(url)
    except CollectorError:
        return None
    match = _LISTING_PATH.match(urlsplit(own).path)
    if not match:
        return None
    words, code = match.groups()
    if "-para-alugar" not in words or not words.endswith(f"-em-{site.city}"):
        return None
    kind = _SLUG_TYPE.match(words)
    bedrooms = _SLUG_BEDROOMS.search(words)
    return Listing(
        source=site.source,
        source_id=code,
        url=own,
        property_type=property_type(kind.group(1)) if kind else None,
        bedrooms=int(bedrooms.group(1)) if bedrooms else None,
        extra={"from_sitemap": True},
    )


def from_item(item: dict[str, Any], site: Site, link: str | None = None) -> Listing:
    """One listing; ``link`` is used when the item has none (a listing page)."""
    code = text(item.get("code"))
    link = text(item.get("url")) or link
    if not code or not link:
        raise CollectorError("a result without code or link")
    contract = next(
        (mapping(c) for c in items(item.get("contracts")) if mapping(c).get("id") == RENT_CONTRACT),
        {},
    )
    rent = _amount(contract.get("price"))
    extra: dict[str, Any] = {}
    total = _amount(contract.get("totalPrice"))
    if total is not None and rent is not None and total > rent:
        extra["total_reported"] = total  # rent plus the fees the site knows
    if count(item.get("suites")):
        extra["suites"] = count(item.get("suites"))
    address = mapping(item.get("address"))
    point = mapping(address.get("coordinate"))
    lat, lon = coordinates(point.get("latitude"), point.get("longitude"))
    photos = [mapping(p).get("src") for p in items(item.get("images"))]
    photo = photos[0] if photos and isinstance(photos[0], str) else None
    return Listing(
        source=site.source,
        source_id=code,
        url=site.own(link),
        title=text(item.get("title")),
        property_type=property_type(item.get("type")),
        rent=rent,
        area_m2=_area(item),
        bedrooms=count(item.get("bedrooms")),
        bathrooms=count(item.get("bathrooms")),
        parking_spaces=count(item.get("garage")),
        street=text(address.get("street")),
        number=text(address.get("number")),
        neighborhood=text(address.get("neighborhood")),
        city=text(address.get("city")),
        lat=lat,
        lon=lon,
        photo_url=photo if photo and photo.startswith("https://") else None,
        extra=extra,
    )


# -- listing pages (stage 3) ------------------------------------------------------


_ROW_START = re.compile(r"([0-9a-f]+):(T([0-9a-f]+),)?")


def _text_row(flight: str, row: str) -> str | None:
    """The text of row ``row``. The stream is read row by row from its start:
    a text row is "<id>:T<hex byte length>,<text>" with no line break after
    it, so where the next row starts is known only from that length; any other
    row ends at a line break."""
    pos, rows = 0, 0
    while pos < len(flight) and rows < _MAX_ROWS:
        rows += 1
        match = _ROW_START.match(flight, pos)
        if match is None:  # not a row start: skip to the next line
            end = flight.find("\n", pos)
            if end < 0:
                return None
            pos = end + 1
            continue
        if match.group(2) is None:
            end = flight.find("\n", match.end())
            if end < 0:
                return None
            pos = end + 1
            continue
        size = int(match.group(3), 16)
        start = match.end()
        # The length counts UTF-8 bytes, which are at least as many as characters.
        value = flight[start : start + size].encode("utf-8")[:size].decode("utf-8", "ignore")
        if match.group(1) == row:
            return value
        pos = start + len(value)
    return None


def _listing_object(flight: str, code: str | None) -> dict[str, Any] | None:
    """The listing's own object, written out in full (the stream also has a
    copy made of references to other rows, which is not read)."""
    decoder = json.JSONDecoder()
    tries = 0
    # The full copy writes its contracts as a list; the other copy, as "$<id>".
    for marker in re.finditer(r'"contracts"\s*:\s*\[', flight):
        pos = marker.start()
        while tries < _MAX_TRIES:
            tries += 1
            pos = flight.rfind("{", 0, pos)
            if pos < 0:
                break
            try:
                value, _ = decoder.raw_decode(flight, pos)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict) and "contracts" in value and "code" in value:
                if code is None or text(value.get("code")) == code:
                    return value
                break  # another listing's object: try the next marker
    return None


def parse_listing_page(
    html: str, site: Site, code: str | None = None, url: str | None = None
) -> ListingPage:
    """Read one listing page at ``url``; ``code`` picks the listing when the
    page also shows others. Contacts and the agent in charge are never read."""
    flight = _flight_text(html)
    if not flight:
        raise CollectorError("no page data in the listing page")
    obj = _listing_object(flight, code)
    if obj is None:
        raise CollectorError("the listing data was not found in the page")
    description = obj.get("description")
    if isinstance(description, str):
        reference = _REFERENCE.match(description)
        if reference:
            description = _text_row(flight, reference.group(1))
    description = _clean_text(description) if isinstance(description, str) else None
    features: list[str] = []
    for key in ("facilities", "condominiumInfrastructure"):
        for entry in items(obj.get(key)):
            slug = text(mapping(entry).get("slug"))
            if slug:
                features.append(slug.lower())
    if obj.get("petFriendly") is True:
        features.append("aceita-pet")
    try:
        listing = from_item(obj, site, url)
    except RESULT_ERRORS:
        listing = None
    if listing is not None:
        changes: dict[str, Any] = {
            "condo_fee": _amount(obj.get("condominiumValue")),
            "property_tax": _amount(obj.get("iptu")),
            "other_fees": _amount(obj.get("insurance")),
        }
        markers = [mapping(m) for m in items(mapping(obj.get("map")).get("markers"))]
        if any(m.get("approximateLocation") is True for m in markers):
            # The map shows the area, not the building: the point is not used.
            extra = {**listing.extra, APPROXIMATE_KEY: True}
            changes.update(lat=None, lon=None, extra=extra)
        listing = replace(listing, **changes)
    return ListingPage(
        description=description,
        site_features=tuple(dict.fromkeys(features)),
        listing=listing,
        page_code=text(obj.get("code")),
    )


def _clean_text(value: str) -> str | None:
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in value.split("\n")]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned or None


class JetimobCollector:
    """One Jetimob site, named by its source in the region file."""

    platform = PLATFORM
    modes = ("rent",)

    def __init__(self, source: str, settings: dict[str, str]) -> None:
        self.name = source
        self.site = Site(source, settings)

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        result = CollectResult()
        if search.mode not in self.modes:
            result.note = "only rent searches are supported for this platform so far"
            return result
        problems: list[str] = []
        page = 1
        try:
            while True:
                if page > MAX_PAGES:
                    problems.append(f"stopped at the limit of {MAX_PAGES} pages")
                    break
                url = self.site.search_url(page)
                response = client.get(url, cache=False)  # results change; never stored
                if response.status != 200:
                    raise CollectorError(f"HTTP {response.status} for {url}")
                total, listings, page_problems = parse_search_page(response.text(), self.site)
                problems += page_problems
                if total is not None:
                    result.reported_total = total
                before = len(result.listings)
                for listing in listings:
                    result.add(listing)
                if len(result.listings) == before:
                    break  # an empty page, or one that repeats what was read
                if (
                    result.reported_total is not None
                    and len(result.listings) >= result.reported_total
                ):
                    break
                page += 1
        except (FetchError, CollectorError) as exc:
            result.note = "; ".join([f"stopped on page {page}: {exc}", *problems])
            return result
        total = result.reported_total
        info: list[str] = []
        if total is not None and len(result.listings) < total:
            # The platform shows at most a few pages of any search (64 results
            # on the sites seen); the sitemap lists every listing page.
            sitemap_problems, info = self._from_sitemap(client, result)
            problems += sitemap_problems
        complete, why = completeness(len(result.listings), result.reported_total)
        result.complete = complete and not problems
        result.note = "; ".join(problems + info + ([why] if why else []))
        return result

    def _from_sitemap(
        self, client: PoliteClient, result: CollectResult
    ) -> tuple[list[str], list[str]]:
        """(problems, information) of completing the results from the sitemap."""
        before = len(result.listings)
        try:
            urls, problems = page_urls(
                client,
                self.site.base_url + "/sitemap.xml",
                lambda url: urlsplit(url).path.startswith("/imovel/"),
                child=lambda url: "imoveis" in urlsplit(url).path,
            )
        except (FetchError, CollectorError) as exc:
            return [f"sitemap not read: {exc}"], []
        for url in urls:
            listing = from_sitemap(url, self.site)
            if listing is not None:
                result.add(listing)  # a listing already read in the search is kept
        added = len(result.listings) - before
        return problems, [f"{added} listings from the sitemap, read in full by the read step"]

    def read(self, client: PoliteClient, listing: Listing) -> ListingPage:
        """Read one listing page; raises FetchError or CollectorError."""
        url = self.site.own(listing.url)
        response = client.get(url, cache=False)
        # How the platform marks a removed listing is not known yet: any
        # answer but 200 is an error, never a removal.
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {url}")
        return parse_listing_page(response.text(), self.site, listing.source_id, url)
