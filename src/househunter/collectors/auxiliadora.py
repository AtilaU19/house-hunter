"""Auxiliadora Predial (auxiliadorapredial.com.br): rent search results.

Search pages are paged with ``page=N`` (22 listings per page) and say how many
results the search has (``totalItems``). Each page carries its listings twice:
in the page data streamed by Next.js (``initialData``: rent, condominium fee,
property tax, address number, coordinates) and in a schema.org JSON-LD block
(rent only). The first is read when present; the second is the fallback when
the page data changes shape.

The page data also holds the names and contacts of the agency and the agent of
each listing. Those fields are never read or stored.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from househunter.collectors.base import (
    RESULT_ERRORS,
    CollectorError,
    CollectResult,
    ListingPage,
    Search,
    completeness,
    coordinates,
    count,
    items,
    mapping,
    money,
    number,
    property_type,
    stated_fee,
    text,
)
from househunter.http import FetchError, PoliteClient
from househunter.models import Listing

BASE_URL = "https://www.auxiliadorapredial.com.br"
# Configuration vocabulary -> the site's tipoImovel values.
_TYPES = {"apartment": "apartamento", "penthouse": "cobertura", "studio": "kitnet-jk"}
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


def search_url(search: Search, page: int) -> str:
    params: dict[str, Any] = {}
    if len(search.property_types) == 1 and search.property_types[0] in _TYPES:
        params["tipoImovel"] = _TYPES[search.property_types[0]]
    if search.min_bedrooms > 1:
        params["quartos"] = search.min_bedrooms  # "at least", as on the site
    if search.max_price is not None:
        params["valorMax"] = int(search.max_price)
    if page > 1:
        params["page"] = page
    path = f"/alugar/residencial/{quote(search.setting('location'), safe='+-')}"
    return BASE_URL + path + ("?" + urlencode(params) if params else "")


def _flight_text(html: str) -> str:
    parts = []
    for chunk in _FLIGHT.findall(html):
        try:
            parts.append(json.loads(f'"{chunk}"'))
        except ValueError:
            continue
    return "".join(parts)


def parse_search_page(html: str) -> tuple[int | None, list[Listing], list[str]]:
    """(total results, listings on this page, problems with single results).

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
                try:
                    listings.append(from_page_data({k: item.get(k) for k in _KEEP}))
                except RESULT_ERRORS as exc:
                    problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
            return total, listings, problems
        if data is not None:
            problems.append("the page data has an unexpected shape; read the JSON-LD instead")
    # Without the page data there is no reliable total: the run stays partial.
    return None, from_json_ld(html, problems), problems


def from_page_data(item: dict[str, Any]) -> Listing:
    code = text(item.get("codigo"))
    if not code:
        raise CollectorError("a result without code")
    values = mapping(item.get("valores"))
    address = mapping(item.get("endereco"))
    category = mapping(item.get("categoria"))
    zeros: list[str] = []
    rent = stated_fee(values.get("valor"), "rent", zeros)
    condo = stated_fee(values.get("valorCondominio"), "condo_fee", zeros)
    tax = stated_fee(values.get("valorIptu"), "property_tax", zeros)
    lat, lon = (None, None)
    if isinstance(item.get("coordenadas"), str) and "," in item["coordenadas"]:
        lat, lon = coordinates(*item["coordenadas"].split(",", 1))
    street = " ".join(
        filter(None, [text(address.get("tipoEndereco")), text(address.get("logradouro"))])
    )
    extra: dict[str, Any] = {}
    if zeros:
        extra["zero_reported"] = zeros
    if money(values.get("valorTotal")) is not None:
        extra["total_reported"] = money(values.get("valorTotal"))
    if count(item.get("suites")) is not None:
        extra["suites"] = count(item.get("suites"))
    link = text(item.get("link"))
    return Listing(
        source="auxiliadora",
        source_id=code,
        # Without a link, the canonical address the site itself gives every
        # listing in its JSON-LD ("@id": .../imovel/aluguel/<code>).
        url=link if link and link.startswith("http") else f"{BASE_URL}/imovel/aluguel/{code}",
        title=text(item.get("titulo")),
        property_type=property_type(category.get("slug")),
        rent=rent,
        condo_fee=condo,
        property_tax=tax,
        area_m2=number(item.get("areaPrivativa")),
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


def from_json_ld(html: str, problems: list[str]) -> list[Listing]:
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
                listings.append(_from_ld_node(node))
            except RESULT_ERRORS as exc:
                problems.append(f"skipped a result: {type(exc).__name__}: {exc}")
    return listings


def _from_ld_node(node: dict[str, Any]) -> Listing:
    code, url = text(node.get("identifier")), text(node.get("url"))
    if not code or not url:
        raise CollectorError("a result without identifier or URL")
    offers = [o for o in items(node.get("offers")) if isinstance(o, dict)]
    offer = offers[0] if offers else {}
    item = mapping(offer.get("itemOffered"))
    geo = mapping(item.get("geo"))
    lat, lon = coordinates(geo.get("latitude"), geo.get("longitude"))
    address = mapping(item.get("address"))
    size = mapping(item.get("floorSize"))
    zeros: list[str] = []
    rent = stated_fee(offer.get("price"), "rent", zeros)
    parking = None
    for feature in items(item.get("amenityFeature")):
        if isinstance(feature, dict) and "vaga" in str(feature.get("name", "")).lower():
            parking = count(feature.get("value"))
    return Listing(
        source="auxiliadora",
        source_id=code,
        url=url,
        property_type=property_type(item.get("accommodationCategory")),
        rent=rent,
        area_m2=number(size.get("value")),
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


def _listing_object(flight: str, code: str | None) -> dict[str, Any] | None:
    """The listing's own object: it has caracteristicaImovel, link and codigo
    (the building's description and similar listings are other objects)."""
    decoder = json.JSONDecoder()
    total = 0
    for marker in re.finditer(r'"caracteristicaImovel"\s*:', flight):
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
            if isinstance(value, dict) and "caracteristicaImovel" in value and "link" in value:
                if code is None or str(value.get("codigo")) == code:
                    return value
                break  # an object of another listing: try the next marker
    return None


def parse_listing_page(html: str, code: str | None = None) -> ListingPage:
    """Read one listing page. ``code`` picks the listing when the page also
    shows others. Agency and agent fields are never read."""
    flight = _flight_text(html)
    if not flight:
        raise CollectorError("no page data in the listing page")
    obj = _listing_object(flight, code)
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
        listing = from_page_data({k: obj.get(k) for k in _KEEP})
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


class AuxiliadoraCollector:
    name = "auxiliadora"

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        result = CollectResult()
        if search.mode != "rent":
            result.note = "only rent searches are supported for this site so far"
            return result
        problems: list[str] = []
        page = 1
        try:
            while True:
                if page > MAX_PAGES:
                    problems.append(f"stopped at the limit of {MAX_PAGES} pages")
                    break
                url = search_url(search, page)
                response = client.get(url, cache=False)
                if response.status != 200:
                    raise CollectorError(f"HTTP {response.status} for {url}")
                total, listings, page_problems = parse_search_page(response.text())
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
            result.note = f"stopped on page {page}: {exc}"
            return result
        complete, why = completeness(len(result.listings), result.reported_total)
        result.complete = complete and not problems
        result.note = "; ".join(problems + ([why] if why else []))
        return result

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
