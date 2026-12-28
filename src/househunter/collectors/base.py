"""What every collector shares: the search it receives, the result it returns
and the parsing helpers for values written by Brazilian listing sites.

A collector reads search result pages only (stage 3 reads each listing). It
keeps what the page states and leaves everything else empty: a value missing
from the page is None, never 0 or a guess.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol

from househunter.config import Config
from househunter.http import PoliteClient
from househunter.models import Listing


class CollectorError(Exception):
    """The site answered, but not in the shape the collector understands."""


def _listed_neighborhoods(cfg: Config) -> tuple[str, ...]:
    """Every tier's neighborhood names, in order and without repeats, when the
    configuration limits the search to them and every tier names some. A tier
    given by a place (no names) means the whole city is searched: ()."""
    if not getattr(cfg, "only_listed_neighborhoods", False):
        return ()
    tiers = cfg.tiers
    if not tiers or not all(tier.neighborhoods for tier in tiers):
        return ()
    return tuple(dict.fromkeys(name for tier in tiers for name in tier.neighborhoods))


def slug(name: str) -> str:
    """A name as a URL word: "Mont'Serrat" -> "mont-serrat". Accents are removed,
    letters are lower case and every run of other characters is one hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", _fold(name).lower()).strip("-")


# Set in a listing's extra when its site says the map point is approximate
# (the area, not the building): such a point is never used.
APPROXIMATE_KEY = "approximate_location"
# Set in a search result's extra when only the listing page tells whether the
# map point is approximate: until it is read, the point rules nothing out.
UNCONFIRMED_KEY = "location_unconfirmed"


@dataclass(frozen=True)
class Search:
    """The part of the configuration a collector needs."""

    mode: str  # "rent" or "buy"
    max_price: float | None  # monthly total (rent) or sale price (buy)
    min_bedrooms: int
    property_types: tuple[str, ...]
    settings: dict[str, str]  # region values for this site (source_settings)
    # Names the user limits the search to (empty: the whole city). A site that
    # can search by neighborhood runs one search per name.
    neighborhoods: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, cfg: Config, source: str) -> Search:
        f = cfg.filters
        if cfg.mode == "rent":
            # Sites filter by rent, which is never above the monthly total, so
            # filtering by the total budget keeps every candidate.
            top = f.max_monthly_total
        else:
            prices = [p for p in (f.max_price, f.max_price_with_parking) if p is not None]
            top = max(prices) if prices else None
        return cls(
            mode=cfg.mode,
            max_price=top,
            min_bedrooms=f.min_bedrooms,
            property_types=f.property_types,
            settings=dict(cfg.region.source_settings.get(source, {})),
            neighborhoods=_listed_neighborhoods(cfg),
        )

    def setting(self, key: str) -> str:
        value = self.settings.get(key)
        if not value:
            raise CollectorError(f"the region file has no source_settings value '{key}'")
        return value


def search_places(search: Search) -> tuple[str | None, ...]:
    """One search per neighborhood the search is limited to, else the single
    search of the whole location (None)."""
    if not search.neighborhoods:
        return (None,)
    return tuple(dict.fromkeys(search.neighborhoods))


@dataclass
class CollectResult:
    listings: list[Listing] = field(default_factory=list)
    complete: bool = False
    note: str = ""
    reported_total: int | None = None  # what the site says it has, when it says
    _keys: set[str] = field(default_factory=set, repr=False)

    def add(self, listing: Listing) -> None:
        """Keep the first sighting of each listing in this run."""
        if listing.key not in self._keys:
            self._keys.add(listing.key)
            self.listings.append(listing)


@dataclass(frozen=True)
class ListingPage:
    """What one listing page says (stage 3), beyond the search results."""

    description: str | None  # the listing text, plain (no HTML)
    site_features: tuple[str, ...]  # the site's own feature words, lower case
    listing: Listing | None  # fields re-read from the page, when it has them
    removed: bool = False  # the page says the listing is no longer offered
    # The code of the listing the page shows, read on its own (not through
    # ``listing``), so a page of another listing is recognized and refused.
    page_code: str | None = None


class Collector(Protocol):
    name: str
    modes: tuple[str, ...]  # the searches it can run: "rent", "buy"

    def collect(self, client: PoliteClient, search: Search) -> CollectResult:
        """Read every search result page; never raise for a block or a cap:
        return what was read with complete=False and the reason in note."""
        ...


# -- parsing helpers ------------------------------------------------------------
# Brazilian sites write 1.234,56. A number that could be read two ways is not
# guessed: the helper returns None and the value stays "not informed".

_BR_THOUSANDS = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?")  # 1.500 / 1.234,56
_BR_DECIMAL = re.compile(r"\d+(?:,\d+)?")  # 1500 / 62,48
_DOT_DECIMAL = re.compile(r"\d+\.\d{1,2}")  # 62.48 (a dot followed by 1-2 digits)
_NUMBER_TOKEN = re.compile(r"\d[\d.,]*")
_NEGATIVE = re.compile(r"(?:^|[\s$])-\d")


def _parse_amount(token: str) -> float | None:
    token = token.rstrip(".,")
    if _BR_THOUSANDS.fullmatch(token):
        return float(token.replace(".", "").replace(",", "."))
    if _BR_DECIMAL.fullmatch(token):
        return float(token.replace(",", "."))
    if _DOT_DECIMAL.fullmatch(token):
        return float(token)
    return None  # e.g. "1.2.3", "1,234.56": ambiguous, not guessed


def _amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    if not isinstance(value, str):
        return None  # a list or an object where a number belongs: a changed layout
    tokens = _NUMBER_TOKEN.findall(value)
    if len(tokens) != 1 or _NEGATIVE.search(value):
        return None  # no number, several ("2 a 3") or a negative one: not guessed
    return _parse_amount(tokens[0])


def money(value: Any) -> float | None:
    """'R$ 1.500' -> 1500.0, 'R$ 1.234,56' -> 1234.56, 1500 -> 1500.0.
    Empty, missing, ambiguous or text without a number ('Consulte') -> None."""
    return _amount(value)


def number(value: Any) -> float | None:
    """A quantity such as an area: '68', '62,48', '1.250' (Brazilian), 62.48."""
    return _amount(value)


def count(value: Any) -> int | None:
    """A whole count such as bedrooms: '2', 2, '2 dormitórios' -> 2; '2,5' -> None."""
    amount = _amount(value)
    return int(amount) if amount is not None and amount.is_integer() else None


# Sites that demand a value get 0,01 or 1,00 typed in when it is not known. No
# price, fee or home is this small: such a value is not informed.
MIN_STATED_FEE = 5.0  # R$
_MIN_FLOOR_AREA = 5.0  # m²


def stated_fee(value: Any, field: str, zeros: list[str]) -> float | None:
    """A price or fee. Zero is not trusted: sites print 0 both for "none" and
    for "not filled in", so it is kept as not informed and noted in ``zeros``. So
    is a token amount (R$ 0,01, R$ 1,00)."""
    amount = money(value)
    if amount is not None and amount < MIN_STATED_FEE:
        zeros.append(field)
        return None
    return amount


def floor_area(value: Any) -> float | None:
    """A home's area in m²; zero or a token value (0,01) is not informed."""
    area = number(value)
    return None if area is not None and area < _MIN_FLOOR_AREA else area


def coordinates(lat: Any, lon: Any) -> tuple[float | None, float | None]:
    """Both coordinates or neither. Zero, empty or out-of-range -> (None, None)."""
    try:
        la, lo = float(str(lat).replace(",", ".")), float(str(lon).replace(",", "."))
    except (TypeError, ValueError):
        return None, None
    if not (math.isfinite(la) and math.isfinite(lo)) or la == 0 or lo == 0:
        return None, None
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None, None
    return la, lo


def mapping(value: Any) -> dict[str, Any]:
    """The value when it is a mapping, else an empty one (a changed layout)."""
    return value if isinstance(value, dict) else {}


def items(value: Any) -> list[Any]:
    """The value when it is a list, else an empty one (a changed layout)."""
    return value if isinstance(value, list) else []


# Errors a single malformed result can raise; it is skipped and noted.
RESULT_ERRORS = (
    CollectorError,
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    OverflowError,
    RecursionError,
)


def completeness(read: int, total: int | None) -> tuple[bool, str]:
    """A run is complete only when it read exactly what the site reports."""
    if total is None:
        return False, f"read {read} listings; the site did not say how many it has"
    if read < total:
        return False, f"read {read} of {total} listings"
    if read > total:
        return False, f"read {read} listings but the site reports {total}: inconsistent"
    return True, ""


def text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    cleaned = re.sub(r"\s+", " ", str(value)).strip()
    return cleaned or None


# Site words for property types, mapped to the configuration's vocabulary.
# Keys have no accents: the lookup folds the site word first (see _fold).
PROPERTY_TYPES = {
    "apartamento": "apartment",
    "apartamentos": "apartment",
    "apartamento-garden": "apartment",
    "garden": "apartment",
    "cobertura": "penthouse",
    "coberturas": "penthouse",
    "duplex": "apartment",
    "triplex": "apartment",
    "kitnet": "studio",
    "kitnet-jk": "studio",
    "kitnet-jk-studio": "studio",
    "quitinete": "studio",
    "jk": "studio",
    "studio": "studio",
    "studios": "studio",
    "flat": "studio",
    "loft": "studio",
    "casa": "house",
    "casas": "house",
    "sobrado": "house",
    "casa-sobrado": "house",
    "casa-em-condominio": "house",
    "casa-residencial": "house",
    "casa-de-condominio": "house",
}


def _fold(word: str) -> str:
    """Without accents: 'casa-em-condomínio' -> 'casa-em-condominio'."""
    decomposed = unicodedata.normalize("NFKD", word)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def property_type(site_word: Any) -> str | None:
    """The configuration's type for a site's word, or the word itself (lower
    case, hyphenated) when it names no residential type."""
    word = text(site_word)
    if word is None:
        return None
    key = word.lower().replace(" ", "-")
    return PROPERTY_TYPES.get(_fold(key), key)


def unlisted_fees(
    total: Any, rent: float | None, condo: float | None, tax: float | None
) -> float | None:
    """What a site's own stated monthly total leaves after the parts it states
    (rent, condominium fee, property tax): the fees it does not list. Zero when
    the total closes (within R$ 1). None when any part is missing, or when the
    parts add up to more than the total (inconsistent, not guessed)."""
    stated = money(total)
    if stated is None or rent is None or condo is None or tax is None:
        return None
    difference = stated - (rent + condo + tax)
    if difference < -1:
        return None
    if abs(difference) <= 1:
        return 0.0
    return round(difference, 2)
