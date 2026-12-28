"""Find listings that are the same property, and listings in the same building.

The same unit is often advertised on several sites, and sometimes twice on one
site, with slightly different price, area, neighborhood and text. Two listings
are joined only on positive evidence: a missing value never makes a match.
Everything here is pure: no I/O, no network, standard library only.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from itertools import combinations

from househunter.features import extract
from househunter.models import Listing

AREA_ABS_TOLERANCE_M2 = 3.0
AREA_REL_TOLERANCE = 0.05
RENT_REL_TOLERANCE = 0.15
BUILDING_RADIUS_M = 40.0
SAME_ADDRESS_RADIUS_M = 15.0
TEXT_MIN_WORDS = 15
TEXT_SHINGLE_SIZE = 3
TEXT_CROSS_SITE_THRESHOLD = 0.6
TEXT_SAME_SITE_THRESHOLD = 0.95
GRID_CELL_M = 100.0
ALL_PAIRS_LIMIT = 2000
EARTH_RADIUS_M = 6_371_000.0
METERS_PER_DEGREE = 111_320.0


@dataclass(frozen=True)
class Item:
    """One listing as dedup sees it."""

    listing: Listing
    description: str | None = None  # the listing page text when known


@dataclass(frozen=True)
class Group:
    """Listings of one property (keys), and the building they share."""

    keys: tuple[str, ...]  # listing keys of one property, sorted
    building: str  # smallest listing key in the building component
    reasons: tuple[str, ...]  # why members were joined


_ABBREVIATIONS = {
    "av": "avenida",
    "avda": "avenida",
    "r": "rua",
    "tv": "travessa",
    "trav": "travessa",
    "pc": "praca",
    "pca": "praca",
    "praca": "praca",
    "al": "alameda",
    "est": "estrada",
    "estr": "estrada",
}
# Words expanded anywhere in a street name (titles and saints).
_TITLES = {
    "dr": "doutor",
    "prof": "professor",
    "profa": "professora",
    "gen": "general",
    "cel": "coronel",
    "des": "desembargador",
    "eng": "engenheiro",
    "sen": "senador",
    "dep": "deputado",
    "pres": "presidente",
    "mal": "marechal",
    "alm": "almirante",
    "cap": "capitao",
    "ten": "tenente",
    "sta": "santa",
    "sto": "santo",
    "n": "nossa",
    "sra": "senhora",
}
_NUMBER = re.compile(r"\d+(?:\.\d{3})*")
# The unit inside a building, written after the street number:
# "100/301", "100 apto 301", "100 ap. 301", "100 - apartamento 301".
_UNIT = re.compile(
    r"(?:/|\b(?:apto?|apartamento|unidade|un|sala|casa|bloco|bl)\b\.?)\s*([0-9a-z]+)",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W_]+")


def _plain(text: str) -> str:
    """Lower case, accents removed."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def normalize_street(street: str | None, number: str | None) -> str | None:
    """'<street type> <name> <number>' in plain text, or None when not stated."""
    if street is None or number is None or not street.strip() or not number.strip():
        return None
    match = _NUMBER.search(number)
    if match is None:
        return None
    digits = match.group().replace(".", "")
    words = _WORD.findall(_plain(street))
    if words and words[-1] == digits:  # "Rua Exemplo 10" with number "10"
        words.pop()
    if not words:
        return None
    words[0] = _ABBREVIATIONS.get(words[0], words[0])
    words = [words[0]] + [_TITLES.get(w, w) for w in words[1:]]
    return " ".join([*words, digits])


def unit_of(number: str | None) -> str | None:
    """The unit written with the street number ("100/301" -> "301"), or None."""
    if not number:
        return None
    first = _NUMBER.search(number)
    if first is None:
        return None
    match = _UNIT.search(_plain(number[first.end() :]))
    return match.group(1).lower() if match else None


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters (haversine)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlam = math.radians(lon2 - lon1)
    h = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def _shingles(text: str | None) -> frozenset[tuple[str, ...]] | None:
    if text is None:
        return None
    words = _WORD.findall(_plain(text))
    if len(words) < TEXT_MIN_WORDS:
        return None
    size = TEXT_SHINGLE_SIZE
    return frozenset(tuple(words[i : i + size]) for i in range(len(words) - size + 1))


def _jaccard(
    a: frozenset[tuple[str, ...]] | None, b: frozenset[tuple[str, ...]] | None
) -> float | None:
    if a is None or b is None:
        return None
    return len(a & b) / len(a | b)


def text_similarity(a: str | None, b: str | None) -> float | None:
    """Jaccard similarity of the word 3-shingles; None when a text has under 15 words."""
    return _jaccard(_shingles(a), _shingles(b))


@dataclass(frozen=True)
class _Place:
    address: str | None  # normalized street and number
    coords: tuple[float, float] | None

    @property
    def unlocated(self) -> bool:
        return self.address is None and self.coords is None


def _place(listing: Listing) -> _Place:
    address = normalize_street(listing.street, listing.number)
    coords = None
    if listing.lat is not None and listing.lon is not None:
        coords = (listing.lat, listing.lon)
    return _Place(address, coords)


def _building_reason(a: _Place, b: _Place) -> str | None:
    if a.address is not None and a.address == b.address:
        return "same address"
    if a.coords is None or b.coords is None:
        return None
    meters = distance_m(a.coords[0], a.coords[1], b.coords[0], b.coords[1])
    if a.address is not None and b.address is not None:
        # Both addresses are stated and differ: the coordinates must nearly coincide.
        limit = SAME_ADDRESS_RADIUS_M
    else:
        limit = BUILDING_RADIUS_M
    if meters <= limit:
        return f"within {meters:.0f} m"
    return None


def same_building(a: Listing, b: Listing) -> str | None:
    """A reason when the two listings are in the same building, else None."""
    return _building_reason(_place(a), _place(b))


@dataclass(frozen=True)
class _Features:
    item: Item
    place: _Place
    shingles: frozenset[tuple[str, ...]] | None
    unit: str | None  # unit number written with the street number
    floor: int | None  # floor stated in the text


def _features(item: Item) -> _Features:
    text = item.description if item.description and item.description.strip() else None
    if text is None:
        text = item.listing.description
    return _Features(
        item,
        _place(item.listing),
        _shingles(text),
        unit_of(item.listing.number),
        extract(text).floor if text else None,
    )


def _close(x: float | None, y: float | None) -> bool:
    """Two stated prices agree within RENT_REL_TOLERANCE; an unstated one never disagrees."""
    if x is None or y is None:
        return True
    return abs(x - y) <= RENT_REL_TOLERANCE * max(x, y)


def _rents_close(a: Listing, b: Listing) -> bool:
    return _close(a.rent, b.rent)


def _sale_prices_close(a: Listing, b: Listing) -> bool:
    return _close(a.sale_price, b.sale_price)


def _other_kind(listing: Listing) -> bool:
    """The ad states only a price of the other kind (an imported rent page in a
    purchase search, or the reverse)."""
    stated = listing.rent is not None or listing.sale_price is not None
    return not stated and bool(listing.extra.get("price_other_kind"))


def _conflict(fa: _Features, fb: _Features) -> bool:
    """True when two listings cannot be the same unit, whatever links them:
    one for rent and one for sale, different stated bedrooms, unit numbers or
    floors, areas or prices apart."""
    la, lb = fa.item.listing, fb.item.listing
    if _other_kind(la) != _other_kind(lb):
        return True
    if la.bedrooms is not None and lb.bedrooms is not None and la.bedrooms != lb.bedrooms:
        return True
    if fa.unit is not None and fb.unit is not None and fa.unit != fb.unit:
        return True
    if fa.floor is not None and fb.floor is not None and fa.floor != fb.floor:
        return True
    if not _rents_close(la, lb) or not _sale_prices_close(la, lb):
        return True
    if la.area_m2 is not None and lb.area_m2 is not None:
        tolerance = max(AREA_ABS_TOLERANCE_M2, AREA_REL_TOLERANCE * max(la.area_m2, lb.area_m2))
        if abs(la.area_m2 - lb.area_m2) > tolerance:
            return True
    return False


def _strength(reason: str) -> float:
    """Order of joining: text matches by similarity, then building matches."""
    match = re.match(r"same text (\d\.\d+)", reason)
    return 1.0 + float(match.group(1)) if match else 1.0


def _match(fa: _Features, fb: _Features) -> str | None:
    la, lb = fa.item.listing, fb.item.listing
    if la.key == lb.key or _conflict(fa, fb):
        return None
    area_a, area_b = la.area_m2, lb.area_m2
    both_areas = area_a is not None and area_b is not None
    similarity = _jaccard(fa.shingles, fb.shingles)

    if la.source == lb.source:
        # Agencies repost the same ad, but units of one building often share a
        # copied description: a repost needs a near-identical text, the same
        # stated area and the same stated rent.
        same_price = (la.rent is not None and la.rent == lb.rent) or (
            la.sale_price is not None and la.sale_price == lb.sale_price
        )
        if (
            similarity is not None
            and similarity >= TEXT_SAME_SITE_THRESHOLD
            and both_areas
            and area_a == area_b
            and same_price
        ):
            return f"same text {similarity:.2f}"
        return None

    building = _building_reason(fa.place, fb.place)
    if building is not None and both_areas and _rents_close(la, lb):
        return f"same building, area {area_a:g}/{area_b:g} m²"
    if similarity is not None and similarity >= TEXT_CROSS_SITE_THRESHOLD:
        if building is not None or fa.place.unlocated or fb.place.unlocated:
            return f"same text {similarity:.2f}"
    return None


def same_property(a: Item, b: Item) -> str | None:
    """A reason when a and b are the same unit, else None."""
    return _match(_features(a), _features(b))


class _UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # The smaller index becomes the root: the result does not depend on order.
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _grid_steps(feats: list[_Features]) -> tuple[float, float]:
    """Cell sizes in degrees (latitude, longitude), at least GRID_CELL_M wide everywhere."""
    lats = [abs(f.place.coords[0]) for f in feats if f.place.coords is not None]
    max_lat = min(89.0, max(lats, default=0.0))
    lat_step = GRID_CELL_M / METERS_PER_DEGREE
    lon_step = lat_step / math.cos(math.radians(max_lat))
    return lat_step, lon_step


def _bucket_pairs(feats: list[_Features]) -> set[tuple[int, int]]:
    """Index pairs that share a normalized address or sit in neighboring grid cells."""
    by_address: dict[str, list[int]] = {}
    by_cell: dict[tuple[int, int], list[int]] = {}
    lat_step, lon_step = _grid_steps(feats)
    for idx, feat in enumerate(feats):
        if feat.place.address is not None:
            by_address.setdefault(feat.place.address, []).append(idx)
        if feat.place.coords is not None:
            lat, lon = feat.place.coords
            cell = (math.floor(lat / lat_step), math.floor(lon / lon_step))
            by_cell.setdefault(cell, []).append(idx)
    pairs: set[tuple[int, int]] = set()
    for idxs in by_address.values():
        pairs.update(combinations(idxs, 2))
    for (cy, cx), idxs in by_cell.items():
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                others = by_cell.get((cy + dy, cx + dx))
                if others is None:
                    continue
                for i in idxs:
                    for j in others:
                        if i < j:
                            pairs.add((i, j))
                        elif j < i:
                            pairs.add((j, i))
    return pairs


def group(items: list[Item]) -> list[Group]:
    """Group listings of the same property, and give each group its building id."""
    ordered = sorted(items, key=lambda it: it.listing.key)
    feats = [_features(it) for it in ordered]
    n = len(feats)
    if n <= ALL_PAIRS_LIMIT:
        pairs = list(combinations(range(n), 2))
    else:
        # Located listings are compared within their buckets; a listing without
        # any location is compared by text with every listing that has a text,
        # so the result does not depend on how many listings there are.
        found = _bucket_pairs(feats)
        texts = [i for i, f in enumerate(feats) if f.shingles is not None]
        for i in texts:
            if feats[i].place.unlocated:
                found.update((min(i, j), max(i, j)) for j in texts if j != i)
        pairs = sorted(found)

    # Join the strongest matches first, and never join two groups that hold a
    # contradiction: A~B and B~C do not make A and C one unit when A and C are
    # different units (two listings of one site not matched to each other,
    # different bedrooms, areas apart).
    matches = []
    for i, j in pairs:
        reason = _match(feats[i], feats[j])
        if reason is not None:
            matches.append((-_strength(reason), i, j, reason))
    matches.sort()
    direct = {(i, j) for _, i, j, _ in matches}
    units = _UnionFind(n)
    members_of: dict[int, list[int]] = {idx: [idx] for idx in range(n)}
    join_reasons: list[tuple[int, str]] = []
    for _, i, j, reason in matches:
        ri, rj = units.find(i), units.find(j)
        if ri == rj:
            join_reasons.append((i, reason))
            continue
        if any(
            _conflict(feats[a], feats[b])
            or (
                feats[a].item.listing.source == feats[b].item.listing.source
                and (min(a, b), max(a, b)) not in direct
            )
            for a in members_of[ri]
            for b in members_of[rj]
        ):
            continue
        units.union(i, j)
        root = units.find(i)
        merged = members_of.pop(ri) + members_of.pop(rj)
        members_of[root] = merged
        join_reasons.append((i, reason))

    members: dict[int, list[int]] = {}
    for idx in range(n):
        members.setdefault(units.find(idx), []).append(idx)
    # Ascending member lists: the first one holds the smallest key of the group.
    components = sorted(members.values(), key=lambda m: m[0])
    group_of = [0] * n
    for g, idxs in enumerate(components):
        for idx in idxs:
            group_of[idx] = g
    reasons: list[set[str]] = [set() for _ in components]
    for i, reason in join_reasons:
        reasons[group_of[i]].add(reason)

    # Buildings: two groups share one only when every located listing of one is
    # in the same building as every located listing of the other (no chains of
    # neighbors 35 m apart becoming one 70 m building).
    buildings = _UnionFind(len(components))
    building_members: dict[int, list[int]] = {g: list(idxs) for g, idxs in enumerate(components)}
    for i, j in sorted(_bucket_pairs(feats)):
        gi, gj = buildings.find(group_of[i]), buildings.find(group_of[j])
        if gi == gj or _building_reason(feats[i].place, feats[j].place) is None:
            continue
        located_i = [m for m in building_members[gi] if not feats[m].place.unlocated]
        located_j = [m for m in building_members[gj] if not feats[m].place.unlocated]
        if all(
            _building_reason(feats[a].place, feats[b].place) is not None
            for a in located_i
            for b in located_j
        ):
            buildings.union(gi, gj)
            root = buildings.find(gi)
            merged = building_members.pop(gi) + building_members.pop(gj)
            building_members[root] = merged

    building_ids: dict[int, str] = {}
    for g, idxs in enumerate(components):
        root = buildings.find(g)
        for idx in idxs:
            key = feats[idx].item.listing.key
            if root not in building_ids or key < building_ids[root]:
                building_ids[root] = key

    result = []
    for g, idxs in enumerate(components):
        result.append(
            Group(
                keys=tuple(sorted(feats[idx].item.listing.key for idx in idxs)),
                building=building_ids[buildings.find(g)],
                reasons=tuple(sorted(reasons[g])),
            )
        )
    return result
