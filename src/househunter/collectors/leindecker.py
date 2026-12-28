"""Leindecker (leindecker.com.br): rent and sale search results.

Search pages are paged with ``pagina/N/`` at the end of the URL; the search's
title says how many listings it has ("521 apartamentos para alugar ..."). A
sale search uses the path word ``comprar`` and its listings are under
``/imovel/venda/``; a rent search uses ``alugar`` and ``/imovel/locacao/``. A
search can be narrowed to one neighborhood (``bairros/<slug>/`` after the city).
Each page streams its listings as Next.js flight data: every listing is an
``article`` element with the class ``imovel-ld`` in a React tree, and its fields
(code, link, title, neighborhood, area, bedrooms, parking, rent) sit in that
tree. Parts of a tree can arrive as separate rows of the stream, referenced as
"$L<id>": they are put back in place before reading.

A listing page carries a schema.org RealEstateListing in a JSON-LD block. The
other JSON-LD blocks (agency, breadcrumbs) are ignored, and agency and contact
data are never read.
"""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any
from urllib.parse import quote, urlsplit

from househunter.collectors.base import (
    RESULT_ERRORS,
    CollectorError,
    CollectResult,
    ListingPage,
    Search,
    completeness,
    count,
    floor_area,
    mapping,
    property_type,
    search_places,
    slug,
    stated_fee,
    text,
)
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

BASE_URL = "https://www.leindecker.com.br"
_SITE_PREFIX = BASE_URL + "/"
# Configuration vocabulary -> the site's category words, one search each. A
# type with no word (or no type at all) uses "imoveis", which holds every type
# (a superset, filtered later) but hits the page limit on a large city.
_TYPE_WORDS = {
    "apartment": ("apartamentos", "duplex"),
    "penthouse": ("coberturas",),
    "studio": ("studios",),
    "house": ("casas", "casas-em-condominio"),
}
_ALL_WORDS = ("imoveis",)
# Configuration mode -> the path word of its search pages.
_PATHS = {"rent": "alugar", "buy": "comprar"}
# The path segment of a listing's URL -> its kind.
_KIND_SEGMENTS = {"venda": "buy", "locacao": "rent"}
MAX_PAGES = 60
_REFERENCE = re.compile(r"^\$L?([0-9a-f]+)$")
_TOTAL = re.compile(r"^\s*(\d[\d.]*)\s+\w")
_NO_RESULTS = re.compile(r"\s*n[ãa]o encontramos\b", re.IGNORECASE)
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.DOTALL)
_ROW = re.compile(r"(?:^|\n)([0-9a-f]+):")
_JSON_LD = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
# A link to another page of this search (not any "pagina/N/" in the page).
_PAGE_LINK = re.compile(r"/busca/finalidade/[^\s\"'<>]*?/pagina/(\d+)/")
_NOT_FOUND = re.compile(r"n[ãa]o encontrad[oa]", re.IGNORECASE)
_BREAK_TAGS = re.compile(r"<\s*br\s*/?\s*>|</\s*(?:p|div|li|h\d)\s*>", re.IGNORECASE)
_ANY_TAG = re.compile(r"<[^>]+>")


def category_words(search: Search) -> tuple[str, ...]:
    """The category words to search, one search each, without repeats."""
    types = search.property_types
    if not types or any(kind not in _TYPE_WORDS for kind in types):
        return _ALL_WORDS
    return tuple(dict.fromkeys(word for kind in types for word in _TYPE_WORDS[kind]))


def search_url(search: Search, page: int, word: str, neighborhood: str | None = None) -> str:
    location = quote(search.setting("location"), safe="+-")
    url = f"{BASE_URL}/busca/finalidade/{_PATHS[search.mode]}/cidade/{location}/"
    if neighborhood is not None:
        url += f"bairros/{slug(neighborhood)}/"
    url += f"categorias/{word}/"
    if page > 1:
        url += f"pagina/{page}/"
    return url


def _flight_text(html: str) -> str:
    parts = []
    for chunk in _FLIGHT.findall(html):
        try:
            parts.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(parts)


def _rows(flight: str) -> list[tuple[str, Any]]:
    """Each row of the flight stream that decodes as JSON (text and module rows
    do not), with its id, in stream order (every row, even a repeated id)."""
    decoder = json.JSONDecoder()
    rows: list[tuple[str, Any]] = []
    for match in _ROW.finditer(flight):
        try:
            value, _ = decoder.raw_decode(flight, match.end())
        except (ValueError, RecursionError):
            continue
        rows.append((match.group(1), value))
    return rows


def _inline(node: Any, rows: dict[str, Any], path: tuple[str, ...] = ()) -> Any:
    """The node with every "$L<id>" reference to another row put in place (a
    reference already being expanded is left as it is: no cycles)."""
    if isinstance(node, str):
        match = _REFERENCE.match(node)
        if match and match.group(1) in rows and match.group(1) not in path:
            ref = match.group(1)
            return _inline(rows[ref], rows, (*path, ref))
        return node
    if isinstance(node, list):
        return [_inline(child, rows, path) for child in node]
    if isinstance(node, dict):
        return {key: _inline(value, rows, path) for key, value in node.items()}
    return node


def _is_element(node: Any) -> bool:
    """A React element: ["$", tag, key, props]."""
    return (
        isinstance(node, list)
        and len(node) >= 4
        and node[0] == "$"
        and isinstance(node[1], str)
        and isinstance(node[3], dict)
    )


def _elements(node: Any):
    """Every React element under ``node``, outermost first."""
    if isinstance(node, list):
        if _is_element(node):
            yield node
            yield from _elements(node[3])
        else:
            for child in node:
                yield from _elements(child)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _elements(value)


def _find_all(node: Any, tag: str):
    return (element for element in _elements(node) if element[1] == tag)


def _find(node: Any, tag: str, class_name: str | None = None) -> list[Any] | None:
    for element in _find_all(node, tag):
        if class_name is None or element[3].get("className") == class_name:
            return element
    return None


def _plain(node: Any) -> str:
    """The text a React node shows, without its markup."""
    if isinstance(node, str):
        return node
    if node is None or isinstance(node, bool):
        return ""
    if isinstance(node, (int, float)):
        return str(node)
    if _is_element(node):
        return _plain(node[3].get("children"))
    if isinstance(node, list):
        return "".join(_plain(child) for child in node)
    return ""


def _first_text(element: list[Any]) -> str | None:
    children = element[3].get("children")
    if isinstance(children, str):
        return children
    if isinstance(children, list):
        return next((child for child in children if isinstance(child, str)), None)
    return None


def _price_text(card: list[Any]) -> str | None:
    """The value written after the "Cód." label in the price block."""
    children = card[3].get("children")
    if not isinstance(children, list):
        return None
    for index, child in enumerate(children):
        if _is_element(child) and child[1] == "small" and "Cód" in _plain(child):
            return next(
                (_plain(later) for later in children[index + 1 :] if _is_element(later)), None
            )
    return None


def _url_kind(url: str | None) -> str | None:
    """ "buy" or "rent" from the path of a listing URL, None when it says neither."""
    segments = set(urlsplit(url or "").path.split("/"))
    for segment, kind in _KIND_SEGMENTS.items():
        if segment in segments:
            return kind
    return None


def _listing(article: list[Any], mode: str) -> Listing:
    code = text(article[3].get("data-codigo"))
    if not code:
        raise CollectorError("a result without code")
    link = next((a for a in _find_all(article, "a") if "href" in a[3]), None)
    if link is None:
        raise CollectorError(f"result {code} without a link")
    href = text(link[3].get("href"))
    if not href or not href.startswith(_SITE_PREFIX):
        raise CollectorError(f"result {code} links outside the site")
    kind = _url_kind(href)
    if kind is None:
        raise CollectorError(f"result {code} does not say whether it is for sale or rent")
    if kind != mode:
        raise CollectorError(f"result {code} is a {kind} listing inside a {mode} search")
    heading = _find(article, "h2")
    bold = _find(heading, "b") if heading is not None else None
    zeros: list[str] = []
    price_field = "sale_price" if kind == "buy" else "rent"
    card = _find(article, "span", "valores-card")
    area = bedrooms = parking = None
    price = stated_fee(_price_text(card) if card is not None else None, price_field, zeros)
    for item in _find_all(article, "li"):
        label = text(_plain(item)) or ""
        if area is None and label.endswith("m²"):
            area = floor_area(label)
        if bedrooms is None and "dormitório" in label.lower():
            bedrooms = count(label)
        if parking is None and "vaga" in label.lower():
            parking = count(label)
    return Listing(
        source="leindecker",
        source_id=code,
        url=href,
        title=text(link[3].get("title")),
        property_type=(property_type(_first_text(heading)) if heading is not None else None),
        rent=price if kind == "rent" else None,
        sale_price=price if kind == "buy" else None,
        area_m2=area,
        bedrooms=bedrooms,
        parking_spaces=parking,
        neighborhood=text(_plain(bold)) if bold is not None else None,
        extra={"zero_reported": zeros} if zeros else {},
    )


def _articles(row: Any) -> list[list[Any]]:
    return [
        element
        for element in _elements(row)
        if element[1] == "article" and element[3].get("className") == "imovel-ld"
    ]


def _last_page(html: str) -> int | None:
    numbers = [int(n) for n in _PAGE_LINK.findall(html)]
    return max(numbers) if numbers else None


def _total(row: Any) -> int | None:
    """The count in the search title: "521 apartamentos para alugar ..." or, with
    no result, "Não encontramos duplex para alugar ..." (0)."""
    box = _find(row, "div", "titulo-busca-ld")
    heading = _find(box, "h1") if box is not None else None
    if heading is None:
        return None
    title = _plain(heading)
    if _NO_RESULTS.match(title):
        return 0
    match = _TOTAL.match(title)
    return count(match.group(1)) if match else None


def parse_search_page(
    html: str, mode: str = "rent"
) -> tuple[list[Listing], int | None, list[str], int | None]:
    """(listings on this page, last page number when the page links to it, problems
    with single results, the search's total when its title says it). ``mode`` is
    the search's: a listing of the other kind is a problem. A listing code
    repeated on the page keeps its first sighting."""
    listings: list[Listing] = []
    problems: list[str] = []
    seen: set[str] = set()
    total: int | None = None
    rows = _rows(_flight_text(html))
    by_id: dict[str, Any] = {}
    for row_id, raw in rows:
        by_id.setdefault(row_id, raw)  # a reference goes to the first row of that id
    for row_id, raw in rows:
        try:
            row = _inline(raw, by_id, (row_id,))
            if total is None:
                total = _total(row)
            articles = _articles(row)
        except RESULT_ERRORS as exc:
            problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
            continue
        for article in articles:
            try:
                listing = _listing(article, mode)
            except RESULT_ERRORS as exc:
                problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
                continue
            if listing.source_id in seen:
                continue
            seen.add(listing.source_id)
            listings.append(listing)
    return listings, _last_page(html), problems, total


class LeindeckerCollector:
    name = "leindecker"
    modes = tuple(_PATHS)

    @staticmethod
    def city_location(city: str, uf: str) -> str:
        """How the site writes a city (both given as lower-case URL words)."""
        return city

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        result = CollectResult()
        if search.mode not in self.modes:
            result.note = "only rent and buy searches are supported for this site"
            return result
        problems: list[str] = []
        reasons: list[str] = []
        totals: list[int | None] = []
        stopped = False
        searches = [
            (word, place) for word in category_words(search) for place in search_places(search)
        ]
        for word, place in searches:
            label = word if place is None else f"{word} in {place}"
            keys, total, stop = self._read_category(client, search, word, place, result, problems)
            totals.append(total)
            if stop is not None:
                problems.append(stop)
                stopped = True  # a block or error ends the whole site
                break
            ok, why = completeness(len(keys), total)
            if not ok:
                reasons.append(f"{label}: {why}")
        if not stopped and all(t is not None for t in totals):
            result.reported_total = sum(t for t in totals if t is not None)
        result.complete = not stopped and not reasons and not problems
        result.note = "; ".join(problems + reasons)
        return result

    def _read_category(
        self,
        client: PoliteClient,
        search: Search,
        word: str,
        place: str | None,
        result: CollectResult,
        problems: list[str],
    ) -> tuple[set[str], int | None, str | None]:
        """Read every page of one category, in one neighborhood or in the whole
        location. Returns the listings read in it, the
        total the site reports for it and, when the reading stopped on a block
        or an error, the reason."""
        label = word if place is None else f"{word} in {place}"
        keys: set[str] = set()
        total: int | None = None
        page = 1
        last: int | None = None
        try:
            while True:
                url = search_url(search, page, word, place)
                response = client.get(url, cache=False)
                if response.status != 200:
                    raise CollectorError(f"HTTP {response.status} for {url}")
                listings, page_last, page_problems, page_total = parse_search_page(
                    response.text(), search.mode
                )
                problems += [f"{label}: {p}" for p in page_problems]
                if page == 1:
                    last = page_last
                    total = page_total
                    if last is not None and total is not None and listings:
                        # Never more pages than the total can fill (plus one
                        # for the overlap), whatever a stray link says.
                        last = min(last, -(-total // len(listings)) + 1)
                    if not listings and total is None:
                        problems.append(
                            f"{label}: no listing and no total on the first page: "
                            "the layout may have changed"
                        )
                for listing in listings:
                    result.add(listing)
                    keys.add(listing.source_id)
                # The site's pages overlap (a listing can show on two pages in a
                # row), so a page of repeats does not mean the end: only an
                # empty page or the last page does. A page whose cards all
                # failed to read is not empty (its problems are noted).
                if not listings and not page_problems:
                    if last is not None and page < last:
                        problems.append(f"{label}: page {page} of {last} was empty")
                    break
                if last is None or page >= last:
                    break
                if page >= MAX_PAGES:
                    problems.append(f"{label}: stopped at the limit of {MAX_PAGES} pages")
                    break
                page += 1
        except (FetchError, CollectorError) as exc:
            return keys, total, f"{label}: stopped on page {page}: {exc}"
        return keys, total, None

    def read(self, client: PoliteClient, listing: Listing) -> ListingPage:
        """Read one listing page; raises FetchError or CollectorError."""
        response = client.get(listing.url, cache=False)
        if response.status in (404, 410):
            # Removed only when the body is the site's "not found" page.
            if _NOT_FOUND.search(response.text()):
                return ListingPage(None, (), None, removed=True)
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        return parse_listing_page(response.text(), listing.source_id)


# -- one listing page (stage 3) -------------------------------------------------


def _listing_nodes(html: str) -> list[dict[str, Any]]:
    nodes = []
    for block in _JSON_LD.findall(html):
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            continue
        for candidate in data if isinstance(data, list) else [data]:
            if isinstance(candidate, dict) and candidate.get("@type") == "RealEstateListing":
                nodes.append(candidate)
    return nodes


def _description(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    broken = _BREAK_TAGS.sub("\n", raw)
    plain = unescape(_ANY_TAG.sub("", broken))
    lines = [re.sub(r"\s+", " ", line).strip() for line in plain.splitlines()]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned or None


def parse_listing_page(html: str, code: str | None = None) -> ListingPage:
    """What one Leindecker listing page says. ``code`` picks the listing when the
    page holds more than one RealEstateListing. Raises CollectorError when the
    page has no RealEstateListing."""
    nodes = _listing_nodes(html)
    if not nodes:
        raise CollectorError("no RealEstateListing in the listing page")
    node = next(
        (n for n in nodes if code is not None and text(n.get("identifier")) == code),
        nodes[0],
    )
    identifier = text(node.get("identifier"))
    url = text(node.get("url"))
    if not identifier or not url:
        raise CollectorError("the listing page has no identifier or URL")
    offers = node.get("offers")
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    offer = mapping(offers)
    address = mapping(node.get("address"))
    size = mapping(node.get("floorSize"))
    zeros: list[str] = []
    # The page's own URL says the kind; a page that says neither is a rent, as before.
    kind = _url_kind(url) or "rent"
    price_field = "sale_price" if kind == "buy" else "rent"
    try:
        price = stated_fee(offer.get("price"), price_field, zeros)
        listing = Listing(
            source="leindecker",
            source_id=identifier,
            url=url,
            title=text(node.get("name")),
            rent=price if kind == "rent" else None,
            sale_price=price if kind == "buy" else None,
            area_m2=floor_area(size.get("value")),
            bedrooms=count(node.get("numberOfRooms")),
            neighborhood=text(address.get("streetAddress")),
            city=text(address.get("addressLocality")),
            extra={"zero_reported": zeros} if zeros else {},
        )
    except RESULT_ERRORS as exc:
        raise CollectorError(f"unexpected listing page data: {exc!r}") from None
    return ListingPage(
        description=_description(node.get("description")),
        site_features=(),
        listing=listing,
        page_code=identifier,
    )
