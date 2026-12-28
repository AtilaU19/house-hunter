"""Assisted import: listing pages that you saved yourself, read from disk.

Some sites refuse scripts (HTTP 403, a verification page, terms that forbid
automated collection). House Hunter does not work around that. Instead you
browse such a site yourself, as anyone would, and save the listing pages you
want ("Save page as", HTML). This step reads those files: it makes no request
at all.

What a saved page states in machine-readable form is read: the schema.org data
(JSON-LD) that most listing sites publish for search engines, and the page's
address and description in its meta tags. Nothing is guessed from the layout.
What the page does not state stays not informed, and the listing text (when
the page carries it) is read for the features, as for collected listings.

Each site becomes a source named after its address (``www.zapimoveis.com.br``
-> ``zapimoveis``). A site that has a collector is refused: collect it
instead, so the two never mix in one source.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import ipaddress
import json
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from househunter.collectors import COLLECTORS
from househunter.collectors.base import (
    coordinates,
    count,
    floor_area,
    items,
    mapping,
    money,
    property_type,
    text,
)
from househunter.config import Config
from househunter.features import extract
from househunter.models import Listing
from househunter.read import within_region, without_contacts
from househunter.state import StateStore

MAX_FILE_BYTES = 20 * 1024 * 1024
PAGE_SUFFIXES = (".html", ".htm")
IMPORT_NOTE = "imported from saved pages"

_JSON_LD = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)
_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_LINK = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([a-zA-Z:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
# Browsers write the page's address into a saved copy ("saved from url").
_SAVED_FROM = re.compile(r"<!--\s*saved from url=\(\d+\)(\S+?)\s*-->", re.IGNORECASE)
_RENT_WORDS = re.compile(r"alug|locac|locaç|rent|lease", re.IGNORECASE)
_SALE_WORDS = re.compile(r"vend|compra|sale|buy|sell", re.IGNORECASE)
_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_-]+)""", re.IGNORECASE)
MAX_NODES = 10_000
_SITE_CODE = re.compile(r"(?:^|[-_/])id-?(\d{5,})(?:\b|$)")
_DIGITS = re.compile(r"(\d{5,})")
# A code at the end of the last path segment: "...-76m2-L2680", "...-23114-MF".
_TRAILING_CODE = re.compile(r"-([A-Za-z]{0,4}\d{3,}(?:-[A-Za-z]{1,4})?)(?:\.html?)?$")
_TYPE_WORDS = ("apartamento", "cobertura", "kitnet", "studio", "loft", "casa", "sobrado")
# schema.org types that describe the dwelling itself.
_DWELLINGS = {
    "apartment": "apartment",
    "singlefamilyresidence": "house",
    "house": "house",
    "residence": None,
    "accommodation": None,
}
# Nodes that describe a listing; the agency's own data inside them is skipped.
_LISTING_TYPES = set(_DWELLINGS) | {"product", "realestatelisting", "offer", "aggregateoffer"}
_FOREIGN = frozenset(
    {
        "seller",
        "provider",
        "author",
        "publisher",
        "brand",
        "offeredBy",
        "creator",
        "broker",
        "agent",
        "realEstateAgent",
        "organizer",
        "member",
        "contactPoint",
        "parentOrganization",
    }
)
# Nodes that describe the agency or the site, never the listing, at any depth.
_AGENCY_TYPES = frozenset(
    {
        "organization",
        "realestateagent",
        "localbusiness",
        "corporation",
        "person",
        "website",
        "webpage",
        "brand",
    }
)
# Query parameters that name the listing on sites without a code in the path.
_ID_PARAMS = frozenset({"id", "codigo", "cod", "code", "ref", "referencia", "imovel", "listing"})
# floorSize units that are square meters (UN/CEFACT "MTK", or written out).
_SQUARE_METERS = {"MTK", "M2", "M²", "SQM"}


class PageError(Exception):
    """A saved page that cannot be imported (the message says why)."""


@dataclass
class ImportOutcome:
    imported: int = 0
    skipped: list[str] = field(default_factory=list)  # "file: reason"
    sources: dict[str, int] = field(default_factory=dict)

    def message(self) -> str:
        parts = [f"imported {self.imported} listing pages"]
        if self.sources:
            per_site = ", ".join(f"{s}: {n}" for s, n in sorted(self.sources.items()))
            parts.append(f"({per_site})")
        if self.skipped:
            parts.append(f"; skipped {len(self.skipped)}")
        return " ".join(parts)


# -- reading one saved page -------------------------------------------------------


def _attrs(tag: str) -> dict[str, str]:
    return {k.lower(): html_lib.unescape(a if a else b) for k, a, b in _ATTR.findall(tag)}


def _meta(html: str) -> dict[str, str]:
    """Meta tags by name or property (first one wins)."""
    found: dict[str, str] = {}
    for tag in _META.findall(html):
        attrs = _attrs(tag)
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key and "content" in attrs and key not in found:
            found[key] = attrs["content"]
    return found


def page_url(html: str) -> str | None:
    """The address the page was saved from: its canonical link, its og:url,
    or the browser's "saved from url" note."""
    for tag in _LINK.findall(html):
        attrs = _attrs(tag)
        if "canonical" in attrs.get("rel", "").lower().split() and attrs.get("href"):
            return attrs["href"].strip()
    meta = _meta(html)
    if meta.get("og:url"):
        return meta["og:url"].strip()
    saved = _SAVED_FROM.search(html)
    return saved.group(1) if saved else None


def _clean_url(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    # Tracking parameters and fragments are not part of the listing's address;
    # a parameter that names the listing is.
    kept = sorted((k, v) for k, v in parse_qsl(parts.query) if k.lower() in _ID_PARAMS and v)
    return urlunsplit(("https", parts.netloc.lower(), parts.path or "/", urlencode(kept), ""))


# Labels of a host that are not the site's name ("www.x.com.br" -> "x").
_HOST_SUFFIXES = {"br", "com", "net", "org", "gov", "edu", "io", "imb", "example"}
_HOST_PREFIXES = {"www", "www2", "m", "app"}


def source_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    try:
        ipaddress.ip_address(host)
        host = ""  # an IP address names no site
    except ValueError:
        pass
    if not host:
        raise PageError(f"no site name in {url}")
    labels = [x for x in host.split(".") if x]
    while len(labels) > 1 and labels[-1] in _HOST_SUFFIXES:
        labels.pop()
    while len(labels) > 1 and labels[0] in _HOST_PREFIXES:
        labels.pop(0)
    name = re.sub(r"[^a-z0-9-]", "", labels[-1]) if labels else ""
    if not name:
        raise PageError(f"no site name in {url}")
    return name


def same_site(host_a: str, host_b: str) -> bool:
    def bare(h: str) -> str:
        h = h.lower()
        return h[4:] if h.startswith("www.") else h

    return bare(host_a) == bare(host_b)


def source_id(url: str) -> str:
    """The site's own code when the address shows one, else a stable digest."""
    parts = urlsplit(url)
    path = parts.path
    match = _SITE_CODE.search(path)
    if match:
        return match.group(1)
    last = [seg for seg in path.split("/") if seg][-1:] or [""]
    digits = _DIGITS.findall(last[0])
    if digits:
        return digits[-1]
    code = _TRAILING_CODE.search(last[0])
    if code:
        return code.group(1)
    for _key, value in parse_qsl(parts.query):
        if re.fullmatch(r"[A-Za-z]{0,4}\d{3,}(?:-[A-Za-z]{1,4})?", value):
            return value
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _walk(
    value: Any, skip: frozenset[str] = frozenset(), skip_types: frozenset[str] = frozenset()
) -> Iterator[dict[str, Any]]:
    """Every object inside ``value``, not entering the keys in ``skip`` nor
    the objects of the types in ``skip_types``."""
    stack = [value]
    seen = 0
    while stack and seen < MAX_NODES:
        seen += 1
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, dict):
            if skip_types and _types(node) & skip_types:
                continue
            yield node
            stack.extend(
                v
                for k, v in reversed(node.items())
                if isinstance(v, (dict, list)) and k not in skip
            )


def _types(node: dict[str, Any]) -> set[str]:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return {str(k).lower() for k in kinds if isinstance(k, str)}


def json_ld(html: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for block in _JSON_LD.findall(html):
        block = block.strip()
        try:
            data = json.loads(block)
        except ValueError:
            try:  # some sites escape the block as HTML
                data = json.loads(html_lib.unescape(block))
            except (ValueError, RecursionError):
                continue
        except RecursionError:
            continue
        found.extend(_walk(data))
    return found


class _Scope:
    """What the page's listing nodes say, without the agency's own data
    (seller, provider...). A value stated differently by two nodes (a page
    that also shows a related listing) is not used: which one is this
    listing's cannot be told."""

    def __init__(self, nodes: list[dict[str, Any]]) -> None:
        roots = [n for n in nodes if _types(n) & _LISTING_TYPES]
        unique: dict[int, dict[str, Any]] = {}
        for root in roots:
            for node in _walk(root, _FOREIGN, _AGENCY_TYPES):
                unique.setdefault(id(node), node)
        self.nodes = list(unique.values())
        self.dwellings = [n for n in self.nodes if _types(n) & set(_DWELLINGS)]
        self.ambiguous: list[str] = []

    def value(self, key: str, nodes: list[dict[str, Any]] | None = None) -> Any:
        found: dict[str, Any] = {}
        for node in self.nodes if nodes is None else nodes:
            value = node.get(key)
            if value not in (None, "", [], {}):
                found.setdefault(json.dumps(value, sort_keys=True, default=str), value)
        stated = [d.get(key) not in (None, "", [], {}) for d in self.dwellings]
        if len(found) > 1 or (len(self.dwellings) > 1 and any(stated) and not all(stated)):
            # Two values, or one stated by one of several dwellings: whose?
            if key not in self.ambiguous:
                self.ambiguous.append(key)
            return None
        return next(iter(found.values()), None)

    def described(self, key: str) -> Any:
        """A descriptive value (name, text, image): the dwelling's first, else
        the one the other listing nodes agree on, but only while nothing on the
        page has shown a second listing (read the facts first)."""
        if self.dwellings:
            value = self.value(key, self.dwellings)
            if value is not None or key in self.ambiguous:
                return value
            if self.ambiguous:
                self.ambiguous.append(key)
                return None
        return self.value(key)

    def price(self) -> float | None:
        prices: set[float] = set()
        offers = 0
        for node in self.nodes:
            if _types(node) & {"offer", "aggregateoffer"}:
                offers += 1
                for amount in (
                    money(node.get("price")),
                    money(node.get("lowPrice")),
                    money(mapping(node.get("priceSpecification")).get("price")),
                ):
                    if amount:
                        prices.add(amount)
                        break
        if len(prices) > 1 or (prices and 1 < len(self.dwellings) > offers):
            self.ambiguous.append("price")
            return None
        return next(iter(prices), None)

    def mode(self, url: str) -> str | None:
        """ "rent" or "buy" when the page's address or offer says so, else None."""
        words = urlsplit(url).path
        for node in self.nodes:
            if _types(node) & {"offer", "aggregateoffer"}:
                words += " " + str(node.get("businessFunction") or "")
        rent, sale = bool(_RENT_WORDS.search(words)), bool(_SALE_WORDS.search(words))
        if rent == sale:
            return None  # neither, or both ("venda e aluguel"): not guessed
        return "rent" if rent else "buy"

    def kind(self, url: str) -> str | None:
        kinds = {_DWELLINGS[t] for n in self.dwellings for t in _types(n) if _DWELLINGS.get(t)}
        category = self.value("accommodationCategory")
        if text(category):
            kinds.add(property_type(category))
        if len(kinds) == 1:
            return kinds.pop()
        if kinds:
            return None  # stated differently: not guessed
        path = urlsplit(url).path.lower()
        for word in _TYPE_WORDS:
            if re.search(rf"(?:^|[/_-]){word}(?:$|[/_-])", path):
                return property_type(word)
        return None


def parse_saved_page(html: str, mode: str) -> tuple[Listing, str | None]:
    """The listing a saved page states, and its text. ``mode`` is the search's
    ("rent" or "buy"): a price counts only when the page says it is of that kind."""
    raw_url = page_url(html)
    url = _clean_url(raw_url) if raw_url else None
    if not url:
        raise PageError("the page does not say its address (canonical link or og:url)")
    if urlsplit(url).path in ("", "/"):
        raise PageError("the page's address is the site's home page, not a listing")
    nodes = json_ld(html)
    lists = [
        n for n in nodes if "itemlist" in _types(n) and len(items(n.get("itemListElement"))) > 1
    ]
    if lists:
        raise PageError("a page of search results: save each listing's own page")
    meta = _meta(html)
    scope = _Scope(nodes)
    price = scope.price()
    if price is None and "price" not in scope.ambiguous:
        price = money(meta.get("product:price:amount"))
    kind = scope.mode(url)
    extra: dict[str, Any] = {"imported": True}
    if price is not None and kind is None:
        extra["price_unclassified"] = price  # rent or sale is not stated
    elif price is not None and kind != mode:
        extra["price_other_kind"] = {kind: price}  # not this search's kind
    # The facts first: a second listing they reveal stops the text fallback.
    address = mapping(scope.value("address"))
    geo = mapping(scope.value("geo"))
    lat, lon = coordinates(geo.get("latitude"), geo.get("longitude"))
    area = _area(scope.value("floorSize"), extra)
    bedrooms = count(scope.value("numberOfBedrooms"))
    bathrooms = count(scope.value("numberOfBathroomsTotal"))
    title = text(scope.described("name")) or text(meta.get("og:title"))
    stated = scope.described("description")
    if isinstance(stated, str):
        description: str | None = html_lib.unescape(stated)  # JSON text may carry entities
    else:
        description = meta.get("og:description")  # already unescaped
    image = scope.described("image") or meta.get("og:image")
    image = image[0] if isinstance(image, list) and image else image
    image = image.get("url") if isinstance(image, dict) else image
    listing = Listing(
        source=source_name(url),
        source_id=source_id(url),
        url=url,
        title=title,
        property_type=scope.kind(url),
        rent=price if kind == "rent" and mode == "rent" else None,
        sale_price=price if kind == "buy" and mode == "buy" else None,
        area_m2=area,
        bedrooms=bedrooms,
        bathrooms=bathrooms,
        street=text(address.get("streetAddress")),
        neighborhood=None,  # schema.org has no field for it; the map point decides
        city=text(address.get("addressLocality")),
        lat=lat,
        lon=lon,
        photo_url=image if isinstance(image, str) and image.startswith("https://") else None,
        extra={**extra, **({"ambiguous": scope.ambiguous} if scope.ambiguous else {})},
    )
    return listing, description.strip() or None if description else None


def _area(size: Any, extra: dict[str, Any]) -> float | None:
    """The floor area in m², when the page states it in square meters."""
    if not isinstance(size, dict):
        return floor_area(size)
    unit = str(size.get("unitCode") or size.get("unitText") or "MTK").strip().upper()
    if unit not in _SQUARE_METERS:
        extra["area_unit"] = unit  # another unit: not converted, not guessed
        return None
    return floor_area(size.get("value"))


def read_page(path: Path) -> str:
    """A saved page's text, in the character set it declares (UTF-8 if none)."""
    raw = path.read_bytes()
    declared = _CHARSET.search(raw[:4096])
    encoding = declared.group(1).decode("ascii", "ignore").lower() if declared else "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


# -- the import step --------------------------------------------------------------


def collected_sites(cfg: Config) -> tuple[set[str], set[str]]:
    """(source names, hosts) of the sites that have a collector."""
    names = set(cfg.sources) | set(COLLECTORS)
    hosts: set[str] = set()
    for factory in COLLECTORS.values():
        base = getattr(sys.modules[factory.__module__], "BASE_URL", None)
        if isinstance(base, str):
            hosts.add(urlsplit(base).hostname or "")
    for settings in cfg.region.source_settings.values():
        if settings.get("base_url"):
            hosts.add(urlsplit(settings["base_url"]).hostname or "")
    hosts.discard("")
    return names, hosts


def saved_pages(paths: Iterable[Path]) -> Iterator[Path]:
    """The page files among ``paths`` (folders are searched; a browser's
    "_files" folder of images and scripts inside them is not)."""
    for path in paths:
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                inner = child.relative_to(path).parts[:-1]
                if child.is_file() and child.suffix.lower() in PAGE_SUFFIXES:
                    if not any(part.endswith("_files") for part in inner):
                        yield child
        else:
            yield path  # a file named on its own: checked by the caller


def run_import(
    cfg: Config,
    paths: Iterable[Path],
    *,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
) -> ImportOutcome:
    outcome = ImportOutcome()
    names, hosts = collected_sites(cfg)
    pages: list[tuple[Path, Listing, str | None]] = []
    first_file: dict[str, Path] = {}
    for path in saved_pages(paths):
        try:
            if path.suffix.lower() not in PAGE_SUFFIXES:
                raise PageError("not a saved page (.html or .htm)")
            if path.stat().st_size > MAX_FILE_BYTES:
                raise PageError(f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
            listing, description = parse_saved_page(read_page(path), cfg.mode)
            host = urlsplit(listing.url).hostname or ""
            if listing.source in names or any(same_site(host, h) for h in hosts):
                raise PageError(f"{host} has a collector: use 'collect' for it")
            if listing.key in first_file:
                raise PageError(f"same listing address as {first_file[listing.key]}")
        except (PageError, ValueError, OSError, RecursionError) as exc:
            outcome.skipped.append(f"{path}: {exc}")
            continue
        first_file[listing.key] = path
        pages.append((path, within_region(listing, cfg.region.bbox), description))
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    try:
        store.claim_mode(cfg.mode)
        runs: dict[str, int] = {}
        for _, listing, description in pages:
            if listing.source not in runs:
                runs[listing.source] = store.start_run(listing.source)
            store.record(runs[listing.source], listing)
            text_ = without_contacts(description)
            store.save_details(
                listing.key,
                removed=False,
                description=text_,
                site_features=(),
                features=asdict(extract(text_, ())),
                page_listing=None,
            )
            outcome.imported += 1
            outcome.sources[listing.source] = outcome.sources.get(listing.source, 0) + 1
        for run_id in runs.values():
            # Never complete: a few saved pages say nothing about the others.
            store.finish_run(run_id, complete=False, note=IMPORT_NOTE)
    finally:
        if own_store:
            store.close()
    for line in outcome.skipped:
        report(f"skipped {line}")
    report(outcome.message())
    return outcome
