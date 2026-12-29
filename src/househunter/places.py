"""Location steps (stage 5): official neighborhood and distance to flood layers.

Both use the listing's coordinates as the site published them (search results,
or the listing page when the results had none). A listing without coordinates
gets no neighborhood and no flood distance: they stay "to confirm", never
guessed from the neighborhood written in the listing.

Layers are public files downloaded once into ``data_dir/layers`` through the
polite client (robots.txt, pause, honest User-Agent): the region file says
where they are.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from househunter.config import Config
from househunter.http import PoliteClient, client_from_config
from househunter.layers import (
    Feature,
    LayerError,
    LayerIndex,
    keep_layers,
    list_layers,
    read_layer,
)
from househunter.read import current
from househunter.shapefile import group_by_name, read_shapefile_zip
from househunter.state import StateStore

T = TypeVar("T")

# Flood distances are measured up to this far; beyond it they are recorded as
# None ("farther than this"), which no threshold needs to tell apart. A listing
# without coordinates gets no row at all: its distance is unknown.
MAX_FLOOD_DISTANCE_M = 20_000.0
_SMALL_WORDS = {"da", "das", "de", "do", "dos", "e"}
_ABBREVIATIONS = {
    "cel": "coronel",
    "gen": "general",
    "dr": "doutor",
    "sta": "santa",
    "sto": "santo",
}


def name_key(name: str) -> str:
    """How neighborhood names are compared: case, accents, spaces, apostrophes,
    dots and common abbreviations do not matter. "CEL. APARICIO BORGES" equals
    "Coronel Aparício Borges"; "Mont'Serrat", "Mont Serrat" and "MONTSERRAT" are
    the same key. The words are joined without spaces after expansion, so the
    key is only ever compared, never shown."""
    plain = unicodedata.normalize("NFKD", name)
    plain = "".join(c for c in plain if not unicodedata.combining(c)).casefold()
    words = re.findall(r"[a-z0-9]+", plain)
    return "".join(_ABBREVIATIONS.get(w, w) for w in words)


def display_name(name: str) -> str:
    """ "VILA  ASSUNÇÃO" -> "Vila Assunção"; "PASSO DA AREIA" -> "Passo da Areia"."""
    words = name.split()
    shown = []
    for i, word in enumerate(words):
        lower = word.lower()
        shown.append(lower if i > 0 and lower in _SMALL_WORDS else lower.capitalize())
    return " ".join(shown)


def layers_dir(cfg: Config) -> Path:
    """Where the public layers live: the configured folder, else data_dir/layers."""
    return cfg.layers_dir if cfg.layers_dir is not None else cfg.data_dir / "layers"


def neighborhoods_name(region_id: str) -> str:
    return f"{region_id}-neighborhoods.zip"


def neighborhoods_file(cfg: Config) -> Path:
    return layers_dir(cfg) / neighborhoods_name(cfg.region.id)


def flood_file(cfg: Config) -> Path:
    return layers_dir(cfg) / str(cfg.region.flood_dataset["file"])


def ensure(
    path: Path,
    url: str,
    client: PoliteClient,
    report: Callable[[str], None],
    read: Callable[[Path], T],
) -> T:
    """What ``read`` takes from the layer file, downloaded once. A new download that
    it cannot read is deleted, so a bad file never stays; an existing file that
    cannot be read says how to get a fresh copy."""
    if not path.exists():
        report(f"downloading {url} (once) into {path} ...")
        client.download(url, path)
        try:
            return read(path)
        except (LayerError, OSError) as exc:
            path.unlink(missing_ok=True)
            raise LayerError(f"the downloaded file is not a usable layer: {exc}") from exc
    try:
        return read(path)
    except (LayerError, OSError) as exc:
        raise LayerError(f"{exc} (delete {path} to download it again)") from exc


def read_neighborhoods(path: Path, layer: Mapping[str, Any]) -> list[Feature]:
    """The polygons of a region's ``neighborhoods`` layer: every row of the file, or
    those whose columns have the values of ``where`` (a file of a whole state)."""
    field = str(layer["name_field"])
    where = {str(k): str(v).strip() for k, v in dict(layer.get("where") or {}).items()}
    features = read_shapefile_zip(path, name_field=field, attributes=tuple(where))
    return [
        f
        for f in features
        if all(str(f.attributes.get(k) or "").strip() == v for k, v in where.items())
    ]


def index_neighborhoods(
    features: list[Feature], name_field: str
) -> tuple[LayerIndex, dict[str, str]]:
    """The neighborhood index and, for each official name, its display name."""
    joined = group_by_name(features, name_field)
    named = [
        Feature({"name": name}, feature.polygons, feature.box) for name, feature in joined.items()
    ]
    return LayerIndex(named), {name: display_name(name) for name in joined}


@dataclass(frozen=True)
class LocateOutcome:
    listings: int
    located: int
    without_coordinates: int
    outside: int  # coordinates in no official neighborhood
    unknown_config_names: tuple[str, ...]  # configured names that are not official

    def message(self) -> str:
        text = (
            f"{self.located} of {self.listings} active listings placed in an official "
            f"neighborhood; {self.without_coordinates} without coordinates; "
            f"{self.outside} outside every neighborhood"
        )
        if self.unknown_config_names:
            text += "; not an official neighborhood name (check the configuration): " + ", ".join(
                self.unknown_config_names
            )
        return text


def _basis(path: Path | None, *parts: object) -> str:
    """What an answer was computed from, in a short text: the layer file (another
    copy has another size or date), how it is read and the point."""
    file = path.stat() if path else None
    seen = (file.st_size, file.st_mtime_ns) if file else None
    return hashlib.sha256(repr((seen, *parts)).encode()).hexdigest()[:24]


def run_locate(
    cfg: Config,
    *,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
) -> LocateOutcome:
    if cfg.region.neighborhoods:
        client = client or client_from_config(cfg)
        path = neighborhoods_file(cfg)
        features = ensure(
            path,
            str(cfg.region.neighborhoods["url"]),
            client,
            report,
            lambda p: read_neighborhoods(p, cfg.region.neighborhoods),
        )
        index, shown = index_neighborhoods(features, str(cfg.region.neighborhoods["name_field"]))
        if not shown:
            raise LayerError(f"{path} has no named neighborhood polygons")
    else:
        # Not every city publishes its neighborhoods. The coordinates are still
        # recorded: the flood distances count only next to them.
        report(f"region {cfg.region.id} has no neighborhood layer: neighborhoods stay to confirm")
        path, index, shown = None, LayerIndex([]), {}
    spec = sorted((str(k), str(v)) for k, v in cfg.region.neighborhoods.items())
    official = {name_key(name) for name in shown}
    configured = [n for tier in cfg.tiers for n in tier.neighborhoods]
    configured += list(cfg.excluded_neighborhoods)
    # Without a layer there is no official name to compare with.
    unknown = tuple(sorted({n for n in configured if shown and name_key(n) not in official}))
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    located = without = outside = 0
    new: list[tuple[str, float | None, float | None, str | None, str]] = []
    try:
        listings = store.active()
        for listing in listings:
            here = current(listing, store.details(listing.key), cfg.region.bbox)
            placed = here.lat is not None and here.lon is not None
            basis = _basis(path, spec, here.lat, here.lon)
            known = store.location(listing.key)
            if known and known["basis"] == basis:
                neighborhood = known["neighborhood"]
            else:
                inside = index.containing(here.lat, here.lon) if placed else []
                neighborhood = shown[str(inside[0].attributes["name"])] if inside else None
                new.append((listing.key, here.lat, here.lon, neighborhood, basis))
            without += not placed
            located += neighborhood is not None
            outside += placed and neighborhood is None
        with store.together():
            for key, lat, lon, neighborhood, basis in new:
                store.save_location(key, lat, lon, neighborhood, basis=basis)
        outcome = LocateOutcome(len(listings), located, without, outside, unknown)
        report(outcome.message())
        return outcome
    finally:
        if own_store:
            store.close()


@dataclass(frozen=True)
class FloodOutcome:
    listings: int
    measured: int
    without_coordinates: int
    known: int = 0  # of the measured ones, how many already were

    def message(self) -> str:
        return (
            f"flood distances measured for {self.measured} of {self.listings} active "
            f"listings ({self.known} already were); "
            f"{self.without_coordinates} without coordinates"
        )


def _keep_only(path: Path, tables: list[str], report: Callable[[str], None]) -> None:
    """Drop from the flood file the layers the region does not use. The whole file
    serves too, so a failure is only told."""
    before = path.stat().st_size
    try:
        if keep_layers(path, tables):
            after = path.stat().st_size
            report(
                f"{path.name}: kept only the flood maps of the region "
                f"({before / 1e6:.0f} MB to {after / 1e6:.0f} MB)"
            )
    except (LayerError, OSError) as exc:
        report(f"{path.name} stays whole: {exc}")


def run_flood(
    cfg: Config,
    *,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
) -> FloodOutcome:
    dataset = cfg.region.flood_dataset
    if not cfg.flood_enabled or not dataset or not dataset.get("layers"):
        why = "flood.enabled is false" if dataset else f"region {cfg.region.id} has no flood layers"
        report(f"{why}: flood distances not measured")
        return FloodOutcome(0, 0, 0)
    client = client or client_from_config(cfg)
    # Only the maps the search chose: another choice needs this step again.
    tables = {k: str(v) for k, v in dict(dataset["layers"]).items() if k in cfg.flood_maps}

    path = flood_file(cfg)

    def check(p: Path) -> None:
        missing = set(tables.values()) - set(list_layers(p))
        if missing:
            raise LayerError(f"{p} has no layer {', '.join(sorted(missing))}")

    ensure(path, str(dataset["download_url"]), client, report, check)
    # Every map of the region stays, so that choosing another needs no new download.
    _keep_only(path, [str(v) for v in dict(dataset["layers"]).values()], report)
    indexes: dict[str, LayerIndex] = {}

    def index_of(layer: str) -> LayerIndex:
        if layer not in indexes:
            index = LayerIndex(read_layer(path, tables[layer]))
            if not len(index):
                # An empty layer would make every listing "far from the flood".
                raise LayerError(f"flood layer {tables[layer]} in {path} has no polygons")
            indexes[layer] = index
        return indexes[layer]

    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    measured = without = known = 0
    new: list[tuple[str, dict[str, float | None], dict[str, str]]] = []
    try:
        listings = store.active()
        for listing in listings:
            here = current(listing, store.details(listing.key), cfg.region.bbox)
            if here.lat is None or here.lon is None:
                without += 1
                new.append((listing.key, {}, {}))  # no row: unknown, to confirm
                continue
            measured += 1
            bases = {
                layer: _basis(path, table, MAX_FLOOD_DISTANCE_M, here.lat, here.lon)
                for layer, table in tables.items()
            }
            stored = store.flood_from(listing.key, bases)
            missing = [layer for layer in tables if layer not in stored]
            if not missing:
                known += 1
                continue
            distances = {
                layer: index_of(layer).nearest_distance_m(here.lat, here.lon, MAX_FLOOD_DISTANCE_M)
                for layer in missing
            }
            new.append((listing.key, {**stored, **distances}, bases))
        with store.together():
            for key, distances, bases in new:
                store.save_flood(key, distances, bases)
        outcome = FloodOutcome(len(listings), measured, without, known)
        report(outcome.message())
        return outcome
    finally:
        if own_store:
            store.close()
