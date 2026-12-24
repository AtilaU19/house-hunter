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
from urllib.parse import quote, urlencode

from househunter.collectors.base import (
    RESULT_ERRORS,
    CollectorError,
    CollectResult,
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
