"""Auxiliadora Predial (auxiliadorapredial.com.br): rent and sale search results.

Search pages are paged with ``page=N`` (22 listings per page) and say how many
results the search has (``totalItems``). Each page carries its listings twice:
in the page data streamed by Next.js (``initialData``: price, condominium fee,
property tax, address number, coordinates) and in a schema.org JSON-LD block
(price only). The first is read when present; the second is the fallback when
the page data changes shape.

A sale search reads ``valor`` as the sale price. The site prints its IPTU
without saying whether it is monthly or yearly (and sometimes as a placeholder),
so for a sale the IPTU is kept only as stated, never as a monthly tax.

A search can be narrowed to neighborhoods: the neighborhood's slug is appended
to the location in the path (``/comprar/residencial/<location>+<slug>``), one
search each. The page data also mixes advertising banners into the listings;
they are skipped.

The page data also holds the names and contacts of the agency and the agent of
each listing. Those fields are never read or stored.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit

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
    search_places,
    slug,
    stated_fee,
    text,
    unlisted_fees,
)
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

BASE_URL = "https://www.auxiliadorapredial.com.br"
# Configuration vocabulary -> the site's tipoImovel values. Apartments have no
# filter that holds them all: the site files garden apartments under a type of
# their own, which "apartamento" leaves out.
_TYPES = {"penthouse": "cobertura", "studio": "kitnet-jk"}
# Configuration mode -> the path word of its search pages.
_PATHS = {"rent": "alugar", "buy": "comprar"}
# The site's word for a listing's kind, as in "negocio" and in listing URLs.
_KIND_WORDS = {"venda": "buy", "aluguel": "rent"}
_FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.DOTALL)
_JSON_LD = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE
)
_INITIAL_DATA = re.compile(r'"initialData"\s*:\s*')
_TOTAL = re.compile(r'"totalItems"\s*:\s*(\d+)')
# How far after the listing data its total is looked for (same props object).
_TOTAL_WINDOW = 20_000
# Fields of a listing that are read; anything else (agency, agent, photos) is not.
_KEEP = (
    "codigo",
    "negocio",
    "link",
    "titulo",
    "categoria",
    "valores",
    "areaPrivativa",
    "dormitorios",
    "banheiros",
    "vagas",
    "suites",
    "endereco",
    "coordenadas",
)
MAX_PAGES = 100


def search_url(
    search: Search, page: int, kind: str | None = None, neighborhood: str | None = None
) -> str:
    """URL of one search page. ``kind`` is one configured type (its own search),
    or None for the search without a type filter. ``neighborhood`` narrows the
    search to one neighborhood, or None for the whole location."""
    params: dict[str, Any] = {}
    if kind is not None:
        params["tipoImovel"] = _TYPES[kind]
    if search.min_bedrooms > 1:
        params["quartos"] = search.min_bedrooms  # "at least", as on the site
    if search.max_price is not None:
        params["valorMax"] = int(search.max_price)
    if page > 1:
        params["page"] = page
    place = search.setting("location")
    if neighborhood is not None:
        place += "+" + slug(neighborhood)
    path = f"/{_PATHS[search.mode]}/residencial/{quote(place, safe='+-')}"
    return BASE_URL + path + ("?" + urlencode(params) if params else "")


def _flight_text(html: str) -> str:
    parts = []
    for chunk in _FLIGHT.findall(html):
        try:
            parts.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(parts)


def parse_search_page(html: str, mode: str = "rent") -> tuple[int | None, list[Listing], list[str]]:
    """(total results, listings on this page, problems with single results).
    ``mode`` is the search's: a result of the other kind is a problem.

    The total is the one that follows the listing data, in the same object:
    a "totalItems" elsewhere in the page (another widget) is not used."""
    flight = _flight_text(html)
    problems: list[str] = []
    match = _INITIAL_DATA.search(flight)
    if match:
        try:
            data, end = json.JSONDecoder().raw_decode(flight, match.end())
        except ValueError:
            data, end = None, match.end()
            problems.append("the page data could not be decoded; read the JSON-LD instead")
        if isinstance(data, list):
            total_match = _TOTAL.search(flight, end, end + _TOTAL_WINDOW)
            total = int(total_match.group(1)) if total_match else None
            listings = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                if not item.get("codigo") and text(item.get("urlBanner")):
                    continue  # an advertising banner, not a listing
                try:
                    listings.append(from_page_data({k: item.get(k) for k in _KEEP}, mode))
                except RESULT_ERRORS as exc:
                    problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
            return total, listings, problems
        if data is not None:
            problems.append("the page data has an unexpected shape; read the JSON-LD instead")
    # Without the page data there is no reliable total: the run stays partial.
    return None, from_json_ld(html, problems, mode), problems


def item_kind(negocio: Any, link: Any) -> str | None:
    """The kind, buy or rent, as a result says it: its own "negocio", else the
    word in its link's path. None when neither says."""
    word = text(negocio)
    if word and word.lower() in _KIND_WORDS:
        return _KIND_WORDS[word.lower()]
    segments = set(urlsplit(text(link) or "").path.split("/"))
    for site_word, kind in _KIND_WORDS.items():
        if site_word in segments:
            return kind
    return None


def _checked_kind(kind: str | None, mode: str | None, code: str) -> str:
    """The kind a result is recorded as. ``mode`` is the search's, or None for a
    listing page, which keeps its own kind. A result that says neither is rent,
    as before, except in a sale search, where it is a problem."""
    if kind is None:
        if mode == "buy":
            raise CollectorError(f"result {code} does not say whether it is for sale or rent")
        return "rent"
    if mode is not None and kind != mode:
        raise CollectorError(f"result {code} is a {kind} listing inside a {mode} search")
    return kind


def from_page_data(item: dict[str, Any], mode: str | None = None) -> Listing:
    code = text(item.get("codigo"))
    if not code:
        raise CollectorError("a result without code")
    kind = _checked_kind(item_kind(item.get("negocio"), item.get("link")), mode, code)
    values = mapping(item.get("valores"))
    address = mapping(item.get("endereco"))
    category = mapping(item.get("categoria"))
    zeros: list[str] = []
    extra: dict[str, Any] = {}
    if kind == "buy":
        sale_price = stated_fee(values.get("valor"), "sale_price", zeros)
        rent = None
        condo = stated_fee(values.get("valorCondominio"), "condo_fee", zeros)
        # The printed IPTU has no stated period: kept as stated, never as monthly.
        tax = other = None
        printed = money(values.get("valorIptu"))
        if printed is not None and printed > 0:
            extra["property_tax_stated"] = printed
    else:
        rent = stated_fee(values.get("valor"), "rent", zeros)
        sale_price = None
        condo = stated_fee(values.get("valorCondominio"), "condo_fee", zeros)
        tax = stated_fee(values.get("valorIptu"), "property_tax", zeros)
        # The site's total closes the monthly cost: what it does not list is other fees.
        other = unlisted_fees(values.get("valorTotal"), rent, condo, tax)
        if money(values.get("valorTotal")) is not None:
            extra["total_reported"] = money(values.get("valorTotal"))
    lat, lon = (None, None)
    if isinstance(item.get("coordenadas"), str) and "," in item["coordenadas"]:
        lat, lon = coordinates(*item["coordenadas"].split(",", 1))
    street = " ".join(
        filter(None, [text(address.get("tipoEndereco")), text(address.get("logradouro"))])
    )
    if zeros:
        extra["zero_reported"] = zeros
    if count(item.get("suites")) is not None:
        extra["suites"] = count(item.get("suites"))
    link = text(item.get("link"))
    word = "venda" if kind == "buy" else "aluguel"
    return Listing(
        source="auxiliadora",
        source_id=code,
        # Without a link, the canonical address the site itself gives every
        # listing in its JSON-LD ("@id": .../imovel/<word>/<code>).
        url=link if link and link.startswith("http") else f"{BASE_URL}/imovel/{word}/{code}",
        title=text(item.get("titulo")),
        property_type=property_type(category.get("slug")),
        rent=rent,
        sale_price=sale_price,
        condo_fee=condo,
        property_tax=tax,
        other_fees=other,
        area_m2=floor_area(item.get("areaPrivativa")),
        bedrooms=count(item.get("dormitorios")),
        bathrooms=count(item.get("banheiros")),
        parking_spaces=count(item.get("vagas")),
        street=street or None,
        number=text(address.get("numero")),
        neighborhood=text(mapping(address.get("bairro")).get("nome")),
        city=text(mapping(address.get("cidade")).get("nome")),
        lat=lat,
        lon=lon,
        extra=extra,
    )


def from_json_ld(html: str, problems: list[str], mode: str | None = None) -> list[Listing]:
    listings = []
    for block in _JSON_LD.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        graph = items(data.get("@graph")) if isinstance(data, dict) else []
        for node in graph:
            if not isinstance(node, dict) or node.get("@type") != "RealEstateListing":
                continue
            try:
                listings.append(_from_ld_node(node, mode))
            except RESULT_ERRORS as exc:
                problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
    return listings


def _from_ld_node(node: dict[str, Any], mode: str | None = None) -> Listing:
    code, url = text(node.get("identifier")), text(node.get("url"))
    if not code or not url:
        raise CollectorError("a result without identifier or URL")
    kind = _checked_kind(item_kind(None, url), mode, code)
    offers = [o for o in items(node.get("offers")) if isinstance(o, dict)]
    offer = offers[0] if offers else {}
    item = mapping(offer.get("itemOffered"))
    geo = mapping(item.get("geo"))
    lat, lon = coordinates(geo.get("latitude"), geo.get("longitude"))
    address = mapping(item.get("address"))
    size = mapping(item.get("floorSize"))
    zeros: list[str] = []
    price = stated_fee(offer.get("price"), "sale_price" if kind == "buy" else "rent", zeros)
    parking = None
    for feature in items(item.get("amenityFeature")):
        if isinstance(feature, dict) and "vaga" in str(feature.get("name", "")).lower():
            parking = count(feature.get("value"))
    return Listing(
        source="auxiliadora",
        source_id=code,
        url=url,
        property_type=property_type(item.get("accommodationCategory")),
        rent=None if kind == "buy" else price,
        sale_price=price if kind == "buy" else None,
        area_m2=floor_area(size.get("value")),
        bedrooms=count(item.get("numberOfBedrooms")),
        bathrooms=count(item.get("numberOfBathroomsTotal")),
        parking_spaces=parking,
        street=text(address.get("streetAddress")),
        city=text(address.get("addressLocality")),
        lat=lat,
        lon=lon,
        extra={"zero_reported": zeros} if zeros else {},
    )


# -- listing pages (stage 3) ------------------------------------------------------

# Numeric entries of caracteristicaImovel, already read as fields.
_MEASURES = frozenset({"areaprivativa", "areatotal", "dormitorios", "banheiros", "vagas", "suites"})
_TEXT_ROW = re.compile(r"(?:^|\n)([0-9a-f]+):T([0-9a-f]+),")
_REFERENCE = re.compile(r"^\$([0-9a-f]+)$")
# Where the site sends a listing that is no longer offered (robots.txt
# disallows fetching it, so it is recognized, not followed).
REMOVED_PATH = "/imovel/nao-encontrado"
_MAX_TRIES = 5000
# Decoding attempts for one page, all markers together: a cap on the cost.
_MAX_TOTAL_TRIES = 20000
_NOT_FOUND = re.compile(r"n[ãa]o encontrad[oa]", re.IGNORECASE)


def _text_rows(flight: str) -> dict[str, str]:
    """Rows written as "<id>:T<hex byte length>,<text>" in the stream."""
    rows = {}
    for match in _TEXT_ROW.finditer(flight):
        size = int(match.group(2), 16)
        start = match.end()
        # The length counts UTF-8 bytes, which are at least as many as characters.
        rows[match.group(1)] = (
            flight[start : start + size].encode("utf-8")[:size].decode("utf-8", errors="ignore")
        )
    return rows


def _objects_around(flight: str, key: str, wanted: set[str]) -> Iterator[dict[str, Any]]:
    """For each place the key shows up, the smallest object around it that has
    every wanted key."""
    decoder = json.JSONDecoder()
    total = 0
    for marker in re.finditer(rf'"{key}"\s*:', flight):
        pos, tries = marker.start(), 0
        while tries < _MAX_TRIES and total < _MAX_TOTAL_TRIES:
            tries += 1
            total += 1
            pos = flight.rfind("{", 0, pos)
            if pos < 0:
                break
            try:
                value, _ = decoder.raw_decode(flight, pos)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict) and wanted <= value.keys():
                yield value
                break


def _listing_object(flight: str, code: str | None) -> dict[str, Any] | None:
    """The listing's own object: it has caracteristicaImovel, link and codigo
    (the building's description and similar listings are other objects)."""
    for value in _objects_around(flight, "caracteristicaImovel", {"caracteristicaImovel", "link"}):
        if code is None or str(value.get("codigo")) == code:
            return value
    return None


def _second_layout(flight: str, code: str | None) -> dict[str, Any] | None:
    """Some listings come in a page that splits the listing's object: one part has
    its code and features (caracteristicasImovel), another its description and the
    building's features. Rewritten with the names of the single object. The prices
    stay the ones of the search result."""
    if code is None:
        return None
    parts = _objects_around(
        flight, "caracteristicasImovel", {"caracteristicasImovel", "codigoImovel"}
    )
    own = next((p for p in parts if str(p["codigoImovel"]) == code), None)
    if own is None:
        return None
    # The part with the description carries no code: used only when it is the only one.
    texts = [
        p
        for p in _objects_around(
            flight, "caracteristicasCondominio", {"caracteristicasCondominio", "descricao"}
        )
        if "categoriaSlug" in p
    ]
    text_part = texts[0] if len(texts) == 1 else {}
    return {
        "codigo": code,
        "caracteristicaImovel": own["caracteristicasImovel"],
        "caracteristicaCondominio": text_part.get("caracteristicasCondominio"),
        "descricao": text_part.get("descricao"),
    }


def parse_listing_page(html: str, code: str | None = None) -> ListingPage:
    """Read one listing page. ``code`` picks the listing when the page also
    shows others. Agency and agent fields are never read."""
    flight = _flight_text(html)
    if not flight:
        raise CollectorError("no page data in the listing page")
    obj = _listing_object(flight, code)
    whole = obj is not None
    if obj is None:
        obj = _second_layout(flight, code)
    if obj is None:
        raise CollectorError("the listing data was not found in the page")
    description = obj.get("descricao")
    if isinstance(description, str):
        reference = _REFERENCE.match(description)
        if reference:
            description = _text_rows(flight).get(reference.group(1))
    description = _clean_text(description) if isinstance(description, str) else None
    features: list[str] = []
    for entry in items(obj.get("caracteristicaImovel")):
        slug = text(mapping(entry).get("slug"))
        if slug and slug.lower() not in _MEASURES and mapping(entry).get("valor") not in (0, "0"):
            features.append(slug.lower())
    for entry in items(obj.get("caracteristicaCondominio")):
        slug = text(mapping(entry).get("slug"))
        if slug:
            features.append(slug.lower())
    for entry in items(obj.get("campanhas")):
        slug = text(mapping(entry).get("slug"))
        if slug == "mobiliado":  # a campaign tag that states a feature
            features.append(slug)
    try:
        listing = from_page_data({k: obj.get(k) for k in _KEEP}) if whole else None
    except RESULT_ERRORS:
        listing = None
    return ListingPage(
        description=description,
        site_features=tuple(dict.fromkeys(features)),
        listing=listing,
        page_code=text(obj.get("codigo")),
    )


def _clean_text(value: str) -> str | None:
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in value.split("\n")]
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return cleaned or None


def search_kinds(search: Search) -> tuple[str | None, ...]:
    """One search per configured type when every type has a site filter, else
    the single search without a type filter (every home, filtered later)."""
    kinds = tuple(dict.fromkeys(search.property_types))
    if kinds and all(kind in _TYPES for kind in kinds):
        return kinds
    return (None,)


def _label(kind: str | None, neighborhood: str | None) -> str:
    label = kind or "all types"
    return label if neighborhood is None else f"{label} in {neighborhood}"


class AuxiliadoraCollector:
    name = "auxiliadora"
    modes = tuple(_PATHS)

    @staticmethod
    def city_location(city: str, uf: str) -> str:
        """How the site writes a city (both given as lower-case URL words)."""
        return f"{uf}+{city}"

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
            (kind, place) for kind in search_kinds(search) for place in search_places(search)
        ]
        for kind, place in searches:
            label = _label(kind, place)
            keys, total, stop = self._read_search(client, search, kind, place, result, problems)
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
        complete = not stopped and not reasons and not problems
        result.complete = complete
        result.note = "; ".join(problems + reasons)
        return result

    def _read_search(
        self,
        client: PoliteClient,
        search: Search,
        kind: str | None,
        place: str | None,
        result: CollectResult,
        problems: list[str],
    ) -> tuple[set[str], int | None, str | None]:
        """Read every page of one search. Returns the listings read in it, the
        total the site reports for it and, when the reading stopped on a block
        or an error, the reason."""
        label = _label(kind, place)
        keys: set[str] = set()
        total: int | None = None
        page = 1
        try:
            while True:
                if page > MAX_PAGES:
                    problems.append(f"{label}: stopped at the limit of {MAX_PAGES} pages")
                    break
                url = search_url(search, page, kind, place)
                response = client.get(url, cache=False)
                if response.status != 200:
                    raise CollectorError(f"HTTP {response.status} for {url}")
                page_total, listings, page_problems = parse_search_page(
                    response.text(), search.mode
                )
                problems += [f"{label}: {p}" for p in page_problems]
                if page_total is not None:
                    total = page_total
                before = len(keys)
                for listing in listings:
                    result.add(listing)
                    keys.add(listing.source_id)
                if len(keys) == before:
                    break  # an empty page, or one that repeats what was read
                if total is not None and len(keys) >= total:
                    break
                page += 1
        except (FetchError, CollectorError) as exc:
            return keys, total, f"{label}: stopped on page {page}: {exc}"
        return keys, total, None

    def read(self, client: PoliteClient, listing: Listing) -> ListingPage:
        """Read one listing page; raises FetchError or CollectorError."""
        response = client.get(listing.url, cache=False, follow_redirects=False)
        location = response.headers.get("location", "")
        if response.status in (301, 302, 303, 307, 308):
            if REMOVED_PATH in location:
                return ListingPage(None, (), None, removed=True)
            if not location:
                raise CollectorError(f"redirect without a target for {listing.url}")
            # An ordinary redirect: go straight to its target (one request, not two).
            response = client.get(urljoin(listing.url, location), cache=False)
        if response.status in (404, 410):
            # Removed only when the body is the site's "not found" page.
            if _NOT_FOUND.search(response.text()):
                return ListingPage(None, (), None, removed=True)
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        if response.status != 200:
            raise CollectorError(f"HTTP {response.status} for {listing.url}")
        return parse_listing_page(response.text(), listing.source_id)
