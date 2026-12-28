"""Foxter (foxterciaimobiliaria.com.br): homes for sale in several cities.

A search is an address made of words, in the order the site itself writes them:
``/imoveis/a-venda/em-porto-alegre-rs/apartamento/nos-bairros-a-ou-b/
entre-0-e-400000/2+quartos``. The page carries its data as JSON
(``__NEXT_DATA__``): the total, the first 24 results and the filters the site
understood. The other pages of a search come from ``/api``, which robots.txt
disallows, so they are never asked for: a search with more than 24 results is
split by neighborhood, then by area, then by price, until each part fits on its
page. Area comes before price because round prices gather too many homes.

A listing page has two map points. ``geolocation`` is the building (checked
against other sites' listings at the same street number); ``lat``/``lng`` is
several hundred meters away and is not used. Broker and contact data are never
read.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from html import unescape
from typing import Any

from househunter.collectors.base import (
    RESULT_ERRORS,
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
    money,
    property_type,
    slug,
    stated_fee,
    text,
)
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

BASE_URL = "https://www.foxterciaimobiliaria.com.br"
# The size and folder the site's own preview image uses.
_PHOTO_URL = "https://images.foxter.com.br/rest/image/outer/1200/1/foxter/wm/"
# Configuration vocabulary -> the site's type words, all in one search.
_TYPE_WORDS = {
    "apartment": ("apartamento", "apartamento-garden"),
    "penthouse": ("cobertura",),
    "studio": ("kitnet-jk-studio",),
    "house": ("casa-residencial", "casa-em-condominio"),
}
PAGE_SIZE = 24
MAX_SEARCHES = 800
_MAX_PARTS = 8  # parts one search is split into at a time
_MAX_AREA = 1000  # m²; the site's filter ends here, and 0 to 1000 means no filter
_USUAL_MIN_AREA = 20  # m²; where area parts start growing, few homes are smaller
_MAX_BEDROOMS = 5  # the site's filter stops at "5+quartos"
_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_BREAK_TAGS = re.compile(r"<\s*br\s*/?\s*>|</\s*(?:p|div|li|h\d)\s*>", re.IGNORECASE)
_ANY_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class _Part:
    """One search: the neighborhoods, prices and areas it covers."""

    places: tuple[str, ...] = ()
    low: int = 0
    high: int | None = None  # None: no maximum price
    small: int = 0
    large: int = _MAX_AREA

    @property
    def label(self) -> str:
        prices = f"R$ {self.low}-{self.high}, " if self.high is not None else ""
        where = f" in {', '.join(self.places)}" if self.places else ""
        return f"{prices}{self.small}-{self.large} m²{where}"

    @property
    def by_area(self) -> bool:
        return (self.small, self.large) != (0, _MAX_AREA)

    def split(self, total: int) -> list[_Part]:
        """Smaller searches that cover this one, or [] when nothing is left to
        split by. Neighbor ranges share their limit, so a value with decimals is
        never between two of them; a listing seen twice counts once."""
        wanted = min(_MAX_PARTS, max(2, math.ceil(total / PAGE_SIZE)))
        if len(self.places) > 1:
            size = math.ceil(len(self.places) / wanted)
            groups = range(0, len(self.places), size)
            return [replace(self, places=self.places[i : i + size]) for i in groups]
        if self.large - self.small > 1:
            limits = _area_limits(self.small, self.large, wanted)
            pairs = zip(limits, limits[1:], strict=False)
            return [replace(self, small=a, large=b) for a, b in pairs]
        if self.high is not None and self.high - self.low > 1:
            width = self.high - self.low
            wanted = min(wanted, width)
            limits = [self.low + width * i // wanted for i in range(wanted + 1)]
            pairs = zip(limits, limits[1:], strict=False)
            return [replace(self, low=a, high=b) for a, b in pairs]
        return []


def _area_limits(small: int, large: int, parts: int) -> list[int]:
    """Limits that grow by the same proportion: most homes are small."""
    start = max(small, _USUAL_MIN_AREA)
    middle = {round(start * (large / start) ** (i / parts)) for i in range(1, parts)}
    inside = sorted(limit for limit in middle if small < limit < large)
    return [small, *(inside or [(small + large) // 2]), large]


def search_url(search: Search, part: _Part) -> str:
    words = ["imoveis", "a-venda", f"em-{search.setting('location')}"]
    kinds = search.property_types
    if kinds and all(kind in _TYPE_WORDS for kind in kinds):
        types = dict.fromkeys(word for kind in kinds for word in _TYPE_WORDS[kind])
        words.append("-ou-".join(types))
    else:
        words.append("residencial")
    names = list(dict.fromkeys(slug(name) for name in part.places))
    if names:
        plural = "s" if len(names) > 1 else ""
        words.append(f"no{plural}-bairro{plural}-{'-ou-'.join(names)}")
    if part.high is not None:
        words.append(f"entre-{part.low}-e-{part.high}")
    if part.by_area:
        words.append(f"com-{part.small}-a-{part.large}-m2")
    if search.min_bedrooms > 1:
        words.append(f"{min(search.min_bedrooms, _MAX_BEDROOMS)}+quartos")
    return f"{BASE_URL}/{'/'.join(words)}"


def _page_props(html: str) -> dict[str, Any]:
    match = _DATA.search(html)
    if not match:
        raise CollectorError("no page data in the page: the layout may have changed")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise CollectorError("the page data could not be decoded") from exc
    return mapping(mapping(mapping(data).get("props")).get("pageProps"))


def parse_search_page(html: str) -> tuple[int, list[Listing], dict[str, Any], list[str]]:
    """(total results, listings shown, the filters the site applied, problems)."""
    props = _page_props(html)
    total = count(props.get("total"))
    if total is None or not isinstance(props.get("results"), list):
        raise CollectorError("no results in the page data: the layout may have changed")
    listings, problems = [], []
    for item in props["results"]:
        try:
            listings.append(from_result(mapping(item)))
        except RESULT_ERRORS as exc:
            problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
    return total, listings, mapping(props.get("filter")), problems


def _code(item: dict[str, Any]) -> str:
    code = text(item.get("code"))
    if not code or not code.isdigit():
        raise CollectorError("a result without code")
    return code


def _fees(item: dict[str, Any], price: Any) -> dict[str, Any]:
    zeros: list[str] = []
    extra: dict[str, Any] = {}
    fields = {
        "sale_price": stated_fee(price, "sale_price", zeros),
        "condo_fee": stated_fee(item.get("condominiumAmountValue"), "condo_fee", zeros),
    }
    # The search result does not say the period of the IPTU: kept as stated.
    printed = money(item.get("iptu"))
    if printed:
        extra["property_tax_stated"] = printed
    if zeros:
        extra["zero_reported"] = zeros
    return {**fields, "extra": extra}


def _photo(item: dict[str, Any]) -> str | None:
    photos = items(mapping(item.get("images")).get("data"))
    path = text(mapping(photos[0]).get("etag")) if photos else None
    return _PHOTO_URL + path if path and re.fullmatch(r"[\w./-]+", path) else None


def from_result(item: dict[str, Any]) -> Listing:
    code = _code(item)
    return Listing(
        source="foxter",
        source_id=code,
        url=f"{BASE_URL}/imovel/{code}",
        title=_plain(item.get("title")),
        property_type=property_type(slug(text(item.get("type")) or "")),
        area_m2=floor_area(item.get("areaPrivate")),
        bedrooms=count(item.get("bedrooms")),
        bathrooms=count(item.get("bathrooms")),
        parking_spaces=count(item.get("parkingSpaces")),
        street=text(item.get("place")),
        neighborhood=text(item.get("district")),
        city=text(item.get("city")),
        photo_url=_photo(item),
        **_fees(item, item.get("price")),
    )


def _plain(value: Any) -> str | None:
    """Text without tags, one space between words."""
    if not isinstance(value, str):
        return None
    return " ".join(unescape(_ANY_TAG.sub(" ", value)).split()) or None


def _description(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    plain = unescape(_ANY_TAG.sub("", _BREAK_TAGS.sub("\n", value)))
    lines = [" ".join(line.split()) for line in plain.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() or None


def parse_listing_page(html: str) -> ListingPage:
    """Read one listing page. Broker and contact fields are never read."""
    product = mapping(_page_props(html).get("product"))
    if not product:
        raise CollectorError("no listing in the page data")
    code = _code(product)
    if product.get("unavailable") is True:
        return ListingPage(None, (), None, removed=True, page_code=code)
    point = items(product.get("geolocation"))
    lat, lon = coordinates(point[1], point[0]) if len(point) == 2 else (None, None)
    street = " ".join(filter(None, [text(product.get("placeType")), text(product.get("place"))]))
    words = [*items(product.get("features")), *items(product.get("developmentFeatures"))]
    listing = Listing(
        source="foxter",
        source_id=code,
        url=f"{BASE_URL}/imovel/{code}",
        title=_plain(product.get("h1")),
        property_type=property_type(slug(text(product.get("type")) or "")),
        area_m2=floor_area(product.get("areaPrivate")),
        bedrooms=count(product.get("bedroomsNumber")),
        bathrooms=count(product.get("bathrooms")),
        parking_spaces=count(product.get("parkingSpaces")),
        street=street or None,
        number=text(product.get("placeNumber")),
        neighborhood=text(product.get("district")),
        city=text(product.get("city")),
        lat=lat,
        lon=lon,
        photo_url=_photo(product),
        **_fees(product, product.get("saleValue")),
    )
    return ListingPage(
        description=_description(product.get("description")),
        site_features=tuple(dict.fromkeys(slug(w) for w in words if isinstance(w, str) and w)),
        listing=listing,
        page_code=code,
    )


class FoxterCollector:
    name = "foxter"
    modes = ("buy",)
    _searches = 0

    @staticmethod
    def city_location(city: str, uf: str) -> str:
        """How the site writes a city (both given as lower-case URL words)."""
        return f"{city}-{uf}"

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        result = CollectResult()
        if search.mode not in self.modes:
            result.note = "this site only sells"
            return result
        top = int(math.ceil(search.max_price)) if search.max_price is not None else None
        problems: list[str] = []
        self._searches = 0
        try:
            # Two spellings of one name are one word of the address.
            names = {slug(name): name for name in reversed(search.neighborhoods) if slug(name)}
            whole = _Part(places=tuple(reversed(names.values())), high=top)
            result.reported_total = self._read_part(client, search, whole, result, problems)
        except (FetchError, CollectorError) as exc:
            result.note = "; ".join([f"stopped: {exc}", *problems])
            return result
        complete, why = completeness(len(result.listings), result.reported_total)
        result.complete = complete and not problems
        result.note = "; ".join(problems + ([why] if why else []))
        return result

    def _read_part(
        self,
        client: PoliteClient,
        search: Search,
        part: _Part,
        result: CollectResult,
        problems: list[str],
    ) -> int:
        """Read one search, in smaller ones when it does not fit on one page;
        returns the total the site reports for it."""
        total, shown = self._search(client, search, part, result, problems)
        if total <= shown:
            return total
        smaller = part.split(total) if shown else []
        if not smaller:
            problems.append(f"{part.label}: {total} results reported, {shown} read")
        for piece in smaller:
            self._read_part(client, search, piece, result, problems)
        return total

    def _search(
        self,
        client: PoliteClient,
        search: Search,
        part: _Part,
        result: CollectResult,
        problems: list[str],
    ) -> tuple[int, int]:
        self._searches += 1
        if self._searches > MAX_SEARCHES:
            raise CollectorError(f"more than {MAX_SEARCHES} searches; stopping")
        url = search_url(search, part)
        response = client.get(url, cache=False)  # results change; never stored
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {url}")
        total, listings, applied, skipped = parse_search_page(response.text())
        prices = (applied.get("startPrice"), applied.get("endPrice"))
        if part.high is not None and prices != (part.low, part.high):
            raise CollectorError(f"the site did not apply the price range of {url}")
        areas = (applied.get("startArea"), applied.get("endArea"))
        if part.by_area and areas != (part.small, part.large):
            raise CollectorError(f"the site did not apply the area range of {url}")
        if part.places and len(items(applied.get("districts"))) != len(part.places):
            raise CollectorError(f"the site did not apply the neighborhoods of {url}")
        problems += skipped
        for listing in listings:
            result.add(listing)
        return total, len(listings) + len(skipped)

    def read(self, client: PoliteClient, listing: Listing) -> ListingPage:
        """Read one listing page; raises FetchError or CollectorError."""
        response = client.get(listing.url, cache=False)
        if response.status in (404, 410):
            return ListingPage(None, (), None, removed=True)
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        return parse_listing_page(response.text())
