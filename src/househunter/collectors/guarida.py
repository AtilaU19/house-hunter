"""Guarida (guarida.com.br): rent search results.

The search page carries its results as JSON in the ``__NEXT_DATA__`` script:
``props.pageProps.search`` with ``imoveis`` (up to 15 listings) and
``paginacao.total``. The site offers no page parameter that a plain request can
use, so a search that has more results than one page is split into two price
ranges, and again, until every range fits in one page. The totals of the two
halves must add up to the total of the range they split; when they do not (a
listing priced between two whole reais, a listing added or removed meanwhile)
the run is reported as partial instead of complete.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from html import unescape
from typing import Any
from urllib.parse import quote, urlencode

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
    stated_fee,
    text,
)
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

BASE_URL = "https://guarida.com.br"
_NEXT_DATA = re.compile(
    r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
# Range queries allowed in one run, whatever the request cap: splitting stops
# there and the run is partial.
MAX_QUERIES = 150
# Configuration vocabulary -> Guarida path words.
_TYPES = {"apartment": ["apartamento"], "penthouse": ["cobertura"], "studio": ["kitnet"]}


# Orders the site offers that tell listings of one price apart.
TIE_ORDERS = ("menor-area", "maior-area")


def search_url(search: Search, low: int, high: int | None, order: str | None = None) -> str:
    """URL of one search; ``low``/``high`` are whole reais, inclusive."""
    words: list[str] = []
    for kind in search.property_types:
        words += [w for w in _TYPES.get(kind, []) if w not in words]
    path = f"/busca/alugar/residencial/{quote(search.setting('location'), safe='+-')}"
    if words and len(words) == len(search.property_types):
        path += "/" + "+".join(words)  # otherwise keep every type: a superset
    params: dict[str, Any] = {}
    if low > 0:
        params["valorMinimo"] = low
    if high is not None:
        params["valorMaximo"] = high
    if search.min_bedrooms > 1:
        params["quartos"] = search.min_bedrooms  # "at least", as on the site
    if order is not None:
        params["ordenacao"] = order
    return BASE_URL + path + ("?" + urlencode(params) if params else "")


def parse_search_page(html: str) -> tuple[int, list[dict[str, Any]]]:
    """(total results of the search, listing objects on this page)."""
    match = _NEXT_DATA.search(html)
    if not match:
        raise CollectorError("no __NEXT_DATA__ script in the search page")
    try:
        data = json.loads(match.group(1))
        search = data["props"]["pageProps"]["search"]
    except (ValueError, KeyError, TypeError) as exc:
        raise CollectorError(f"unexpected search data: {exc!r}") from None
    if search is None:  # the site's way of saying "no results"
        return 0, []
    try:
        total = int(search["paginacao"]["total"])
        found = search["imoveis"]
    except (KeyError, TypeError, ValueError) as exc:
        raise CollectorError(f"unexpected search data: {exc!r}") from None
    if total < 0 or not isinstance(found, list):
        raise CollectorError("unexpected search data: bad total or result list")
    return total, [item for item in found if isinstance(item, dict)]


def to_listing(item: dict[str, Any]) -> Listing:
    code = text(item.get("codigo"))
    path = text(item.get("url"))
    if not code or not path:
        raise CollectorError("a result without code or URL")
    props = {
        p.get("slug"): p.get("valor")
        for p in items(item.get("propriedades"))
        if isinstance(p, dict)
    }
    values = mapping(item.get("valores"))
    street, number_ = _split_street(text(item.get("logradouro")))
    neighborhood, city = _split_place(text(item.get("endereco")))
    lat, lon = coordinates(item.get("latitude"), item.get("longitude"))
    kind = mapping(item.get("tipo"))
    photos = [p for p in items(item.get("fotos")) if isinstance(p, dict) and p.get("url")]
    features = mapping(item.get("caracteristicas"))
    zeros: list[str] = []
    rent = stated_fee(values.get("valor"), "rent", zeros)
    condo = stated_fee(values.get("condominio"), "condo_fee", zeros)
    tax = stated_fee(values.get("iptu"), "property_tax", zeros)
    service = stated_fee(values.get("servico"), "other_fees", zeros)
    # The fire insurance is yearly and the site's total leaves it out: its
    # monthly share is added to the service fee. With either of them missing
    # (or printed as 0) the sum would be partial: other fees stay not informed.
    yearly_fire = money(values.get("seguroFogo"))
    fees = round(service + yearly_fire / 12, 2) if service and yearly_fire else None
    extra: dict[str, Any] = {}
    if zeros:
        extra["zero_reported"] = zeros
    for key, name in (("total", "total_reported"), ("seguroFogo", "fire_insurance")):
        if money(values.get(key)) is not None:
            extra[name] = money(values.get(key))
    if count(props.get("suite")) is not None:
        extra["suites"] = count(props.get("suite"))
    if items(features.get("imovel")):
        extra["features"] = [str(f) for f in features["imovel"]]
    return Listing(
        source="guarida",
        source_id=code,
        url=BASE_URL + path if path.startswith("/") else path,
        title=text(item.get("titulo")),
        property_type=property_type(kind.get("slug")),
        rent=rent,
        condo_fee=condo,
        property_tax=tax,
        other_fees=fees,
        area_m2=floor_area(props.get("area")),
        bedrooms=count(props.get("dormitorios")),
        bathrooms=count(props.get("banheiro")),
        parking_spaces=count(props.get("vaga")),
        street=street,
        number=number_,
        neighborhood=neighborhood,
        city=city,
        lat=lat,
        lon=lon,
        photo_url=photos[0]["url"] if photos and str(photos[0]["url"]).startswith("http") else None,
        extra=extra,
    )


def _split_street(value: str | None) -> tuple[str | None, str | None]:
    """'Avenida Exemplo, 123' -> ('Avenida Exemplo', '123')."""
    if not value:
        return None, None
    street, _, rest = value.partition(",")
    return text(street), text(rest)


def _split_place(value: str | None) -> tuple[str | None, str | None]:
    """'Bairro, Cidade - RS' -> ('Bairro', 'Cidade')."""
    if not value:
        return None, None
    neighborhood, _, rest = value.partition(",")
    return text(neighborhood), text(rest.rsplit(" - ", 1)[0]) if rest else None


class GuaridaCollector:
    name = "guarida"
    modes = ("rent",)
    _queries = 0

    @staticmethod
    def city_location(city: str, uf: str) -> str:
        """How the site writes a city (both given as lower-case URL words)."""
        return f"{city}-{uf}"

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        result = CollectResult()
        if search.mode not in self.modes:
            result.note = "only rent searches are supported for this site so far"
            return result
        top = int(search.max_price) if search.max_price is not None else None
        problems: list[str] = []
        self._queries = 0
        try:
            total = self._range(client, search, 0, top, result, problems)
        except (FetchError, CollectorError) as exc:
            result.note = "; ".join([f"stopped: {exc}", *problems])
            return result
        result.reported_total = total
        complete, why = completeness(len(result.listings), total)
        result.complete = complete and not problems
        result.note = "; ".join(problems + ([why] if why else []))
        return result

    def _range(
        self,
        client: PoliteClient,
        search: Search,
        low: int,
        high: int | None,
        result: CollectResult,
        problems: list[str],
    ) -> int:
        total, found, keys = self._search(client, search_url(search, low, high), result, problems)
        if total < len(found):
            problems.append(f"R$ {low}-{high}: {len(found)} results shown but {total} reported")
            return total
        if total == len(found):
            return total
        if not found:
            # The site reports results it does not show: splitting would not help.
            problems.append(f"R$ {low}-{high}: {total} results reported, none shown")
            return total
        if high is None:
            # Without a max price there is no range to split.
            problems.append(f"{total} results and no max price to split them by")
            return total
        if high <= low:
            # One price, more than one page: the site offers no page
            # parameter, but its smallest-area and largest-area orders show
            # the two ends of the list; together they cover up to two pages.
            # Only listings that were kept count as read.
            seen = set(keys)
            for order in TIE_ORDERS:
                url = search_url(search, low, high, order)
                again, _, keys = self._search(client, url, result, problems)
                if again != total:
                    problems.append(f"R$ {low}: {again} results by area order, not {total}")
                seen.update(keys)
            if len(seen) < total:
                problems.append(f"{total} results at R$ {low}: read {len(seen)} of them")
            return total
        middle = (low + high) // 2
        below = self._range(client, search, low, middle, result, problems)
        above = self._range(client, search, middle + 1, high, result, problems)
        if below + above != total:
            problems.append(f"R$ {low}-{high}: halves add up to {below + above}, not {total}")
        return total

    def _search(
        self, client: PoliteClient, url: str, result: CollectResult, problems: list[str]
    ) -> tuple[int, list[dict[str, Any]], set[str]]:
        """Fetch one search page and keep its results; returns the reported
        total, the items shown and the keys of the listings kept from them."""
        self._queries += 1
        if self._queries > MAX_QUERIES:
            raise CollectorError(f"more than {MAX_QUERIES} range queries; stopping")
        response = client.get(url, cache=False)  # results change; never stored
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {url}")
        total, found = parse_search_page(response.text())
        keys: set[str] = set()
        for item in found:
            try:
                listing = to_listing(item)
            except RESULT_ERRORS as exc:
                problem = f"skipped a result: {type(exc).__name__}: {exc}"
                if problem not in problems:  # the same result seen again
                    problems.append(problem)
                continue
            result.add(listing)
            keys.add(listing.key)
        return total, found, keys

    def read(self, client: PoliteClient, listing: Listing) -> ListingPage:
        """Read one listing page; raises FetchError or CollectorError."""
        response = client.get(listing.url, cache=False)
        if response.status in (404, 410):
            # Removed only when the body is the site's "not found" page; a bare
            # 404 (an error page, a wrong URL) says nothing about the listing.
            page = parse_listing_page(response.text())
            if page.removed:
                return page
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        return parse_listing_page(response.text())


# -- one listing page (stage 3) -------------------------------------------------
# The listing page carries the same __NEXT_DATA__ JSON, with one object,
# ``props.pageProps.imovel``. Its ``similares`` (other listings), agent and
# contact data are never read.

_BREAK_TAGS = re.compile(r"<\s*br\s*/?\s*>|</\s*(?:p|div|li|h\d)\s*>", re.IGNORECASE)
_ANY_TAG = re.compile(r"<[^>]+>")


def parse_listing_page(html: str) -> ListingPage:
    """What one Guarida listing page says. Raises CollectorError when the page
    does not have the expected layout; returns ``removed=True`` when the site
    no longer offers the listing."""
    match = _NEXT_DATA.search(html)
    if not match:
        raise CollectorError("no __NEXT_DATA__ script in the listing page")
    try:
        data = json.loads(match.group(1))
        page_props = data["props"]["pageProps"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise CollectorError(f"unexpected listing page data: {type(exc).__name__}") from None
    if not isinstance(page_props, dict):
        raise CollectorError("unexpected listing page data: pageProps is not an object")
    if "imovel" not in page_props:
        raise CollectorError("unexpected listing page data: no 'imovel'")
    imovel = page_props["imovel"]
    if imovel is None:
        # The site's own "not found" page (HTTP 404 with "imovel": null).
        return ListingPage(description=None, site_features=(), listing=None, removed=True)
    if not isinstance(imovel, dict):
        raise CollectorError("unexpected listing page data: imovel is not an object")
    return ListingPage(
        description=_description(imovel),
        site_features=_site_features(imovel.get("caracteristicas")),
        listing=_page_listing(imovel),
        page_code=text(imovel.get("codigo")),
    )


def _description(imovel: dict[str, Any]) -> str | None:
    raw = imovel.get("descricao")
    if isinstance(raw, str):
        return _plain_lines(raw)
    html = imovel.get("descricaoHtml")
    if isinstance(html, str):
        broken = _BREAK_TAGS.sub("\n", html)
        return _plain_lines(unescape(_ANY_TAG.sub("", broken)))
    return None


def _plain_lines(raw: str) -> str | None:
    """Collapse whitespace inside each line; keep the line breaks between paragraphs."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned or None


def _site_features(value: Any) -> tuple[str, ...]:
    groups = mapping(value)
    found: list[str] = []
    for key in ("imovel", "condominio"):
        for feature in items(groups.get(key)):
            word = text(feature)
            if word and word.lower() not in found:
                found.append(word.lower())
    return tuple(found)


def _page_listing(imovel: dict[str, Any]) -> Listing | None:
    # Only the first photo is ever read; to_listing takes it from this list.
    trimmed = {**imovel, "fotos": items(imovel.get("fotos"))[:1]}
    try:
        listing = to_listing(trimmed)
    except RESULT_ERRORS:
        return None
    # The page's ``endereco`` is not split for the place: the breadcrumbs say it.
    places = {"bairro": None, "cidade": None}
    for crumb in items(imovel.get("breadcrumbs")):
        kind = mapping(crumb).get("tipo")
        if isinstance(kind, str) and kind in places and places[kind] is None:
            places[kind] = text(mapping(crumb).get("nome"))
    try:
        return replace(listing, neighborhood=places["bairro"], city=places["cidade"])
    except RESULT_ERRORS:
        return None
