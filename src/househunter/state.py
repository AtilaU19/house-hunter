"""Local state shared by every step and kept between runs (SQLite).

Each collection run of a site records the listings it saw. Comparing a run
with what was stored tells what is new, what changed price, what changed in
other ways, what came back and, only after a *complete* run, what went
offline. A run stopped early (a block, the request cap, an error) never marks
listings as gone: not seeing an ad in a partial run says nothing about it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from househunter.models import PRICE_FIELDS, Listing

SCHEMA_VERSION = 8
_TABLES = frozenset(
    {
        "meta",
        "runs",
        "listings",
        "observations",
        "details",
        "groups",
        "locations",
        "flood",
        "results",
        "price_references",
        "transit",
    }
)

# What each listing page said (stage 3). One row per listing, replaced on each
# read. Added in schema 2.
_DETAILS = """
CREATE TABLE details (
    key TEXT PRIMARY KEY REFERENCES listings(key),
    read_at TEXT NOT NULL,
    removed INTEGER NOT NULL,
    description TEXT,
    site_features TEXT NOT NULL,
    features TEXT NOT NULL,
    page_listing TEXT
);
"""
# Which listings are the same property and which share a building (stage 4).
# Replaced as a whole by each dedup run. Added in schema 3.
_GROUPS = """
CREATE TABLE groups (
    key TEXT PRIMARY KEY REFERENCES listings(key),
    group_id TEXT NOT NULL,
    building TEXT NOT NULL,
    reasons TEXT NOT NULL,
    computed_at TEXT NOT NULL
);
CREATE INDEX groups_group ON groups (group_id);
"""
# Where each listing is (stage 5): the coordinates used, the official
# neighborhood they fall in, and the distance to each flood layer. Replaced on
# each run. Added in schema 4.
_PLACES = """
CREATE TABLE locations (
    key TEXT PRIMARY KEY REFERENCES listings(key),
    lat REAL,
    lon REAL,
    neighborhood TEXT,
    located_at TEXT NOT NULL
);
CREATE TABLE flood (
    key TEXT NOT NULL REFERENCES listings(key),
    layer TEXT NOT NULL,
    distance_m REAL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (key, layer)
);
"""
# The ranked result of each property (stage 6), replaced as a whole by each
# score run. Added in schema 5.
_RESULTS = """
CREATE TABLE results (
    group_id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    position INTEGER NOT NULL,
    data TEXT NOT NULL,
    computed_at TEXT NOT NULL
);
"""
# Reference R$/m² per neighborhood from real sales (stage 2b, buy searches).
# Replaced as a whole by each prices run. Added in schema 6.
_PRICE_REFERENCES = """
CREATE TABLE price_references (
    neighborhood_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price_per_m2 REAL NOT NULL,
    samples INTEGER NOT NULL,
    low REAL NOT NULL,
    high REAL NOT NULL,
    computed_at TEXT NOT NULL
);
"""
# The quickest direct line from each listing to each place that asks for one,
# with what it was computed for. Replaced as a whole. Added in schema 7.
_TRANSIT = """
CREATE TABLE transit (
    key TEXT NOT NULL REFERENCES listings(key),
    place TEXT NOT NULL,
    data TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (key, place)
);
"""
# What each place and flood distance was computed from (the layer file, its table and
# the point), so that only what changed is computed again. Added in schema 8.
_BASIS = """
ALTER TABLE locations ADD COLUMN basis TEXT NOT NULL DEFAULT '';
ALTER TABLE flood ADD COLUMN basis TEXT NOT NULL DEFAULT '';
"""
# Upgrades from each older schema, applied in order, each in one transaction.
_UPGRADES = {
    1: (
        "BEGIN;\n"
        + _DETAILS
        + "UPDATE meta SET value = '2' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    2: (
        "BEGIN;\n"
        + _GROUPS
        + "UPDATE meta SET value = '3' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    3: (
        "BEGIN;\n"
        + _PLACES
        + "UPDATE meta SET value = '4' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    4: (
        "BEGIN;\n"
        + _RESULTS
        + "UPDATE meta SET value = '5' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    5: (
        "BEGIN;\n"
        + _PRICE_REFERENCES
        + "UPDATE meta SET value = '6' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    6: (
        "BEGIN;\n"
        + _TRANSIT
        + "UPDATE meta SET value = '7' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
    7: (
        "BEGIN;\n" + _BASIS + "UPDATE meta SET value = '8' WHERE key = 'schema_version';\nCOMMIT;\n"
    ),
}


class StateError(RuntimeError):
    """The state database cannot be used as asked."""


class ChangeKind(str, Enum):
    NEW = "new"
    REAPPEARED = "reappeared"
    PRICE_CHANGED = "price_changed"
    CHANGED = "changed"
    UNCHANGED = "unchanged"


@dataclass(frozen=True)
class Change:
    key: str
    kind: ChangeKind
    previous_prices: dict[str, float | None] | None
    prices: dict[str, float | None]


@dataclass(frozen=True)
class RunSummary:
    run_id: int
    source: str
    started_at: str
    finished_at: str | None
    complete: bool | None
    note: str
    counts: dict[str, int]
    gone: tuple[str, ...]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


_SCHEMA = """
BEGIN;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    complete INTEGER,
    note TEXT NOT NULL DEFAULT '',
    counts TEXT
);
CREATE TABLE listings (
    key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    data TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'gone')),
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_run_id INTEGER NOT NULL REFERENCES runs(id),
    gone_at TEXT
);
CREATE INDEX listings_source ON listings (source, status);
CREATE TABLE observations (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    key TEXT NOT NULL REFERENCES listings(key),
    observed_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    prices TEXT NOT NULL,
    previous_prices TEXT,
    PRIMARY KEY (run_id, key)
);
{details}
{groups}
{places}
{results}
{price_references}
{transit}
{basis}
INSERT INTO meta (key, value) VALUES ('schema_version', '{version}');
COMMIT;
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _load(text: str, what: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError) as exc:
        raise StateError(f"the state database has an unreadable {what}: {exc}") from None


def _listing(text: str) -> Listing:
    try:
        return Listing.from_dict(_load(text, "listing"))
    except (TypeError, ValueError) as exc:
        raise StateError(f"the state database has an invalid listing: {exc}") from None


def _without_prices(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in PRICE_FIELDS}


class StateStore:
    """The state database. Use as a context manager or call close()."""

    def __init__(self, path: str | Path, *, now: Callable[[], datetime] = utc_now):
        self.path = Path(path)
        self._now = now
        self._together = False
        try:
            if str(path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(path))
        except (OSError, sqlite3.Error) as exc:
            raise StateError(f"cannot open {self.path}: {exc}") from exc
        try:
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except sqlite3.DatabaseError as exc:
            self._db.close()
            raise StateError(f"{self.path} is not a usable state database: {exc}") from exc
        except StateError:
            self._db.close()
            raise

    # -- lifecycle ----------------------------------------------------------

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        if self._together:
            yield self._db
            return
        with self._db:
            yield self._db

    @contextmanager
    def together(self) -> Iterator[None]:
        """Write everything saved inside at once: all of it or, on an error, nothing.
        Each write by itself waits for the disk, which thousands of them turn into
        seconds. Keep it short: nobody else can write meanwhile. One inside another is
        part of the outer one."""
        if self._together:
            yield
            return
        with self._db:
            self._together = True
            try:
                yield
            finally:
                self._together = False

    def _stamp(self) -> str:
        moment = self._now()
        if moment.tzinfo is None:
            raise StateError("the clock must return timezone-aware datetimes")
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")

    def _migrate(self) -> None:
        tables = {
            r[0] for r in self._db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not tables:
            # One transaction: an interrupted first run leaves an empty file,
            # never tables without a schema version.
            try:
                self._db.executescript(
                    _SCHEMA.format(
                        version=SCHEMA_VERSION,
                        details=_DETAILS,
                        groups=_GROUPS,
                        places=_PLACES,
                        results=_RESULTS,
                        price_references=_PRICE_REFERENCES,
                        transit=_TRANSIT,
                        basis=_BASIS,
                    )
                )
            except sqlite3.Error:
                if self._db.in_transaction:
                    self._db.rollback()
                raise
            return
        if "meta" not in tables:
            raise StateError(f"{self.path} is not a House Hunter state database")
        row = self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        try:
            version = int(row[0]) if row else 0
        except (TypeError, ValueError):
            raise StateError(f"{self.path} has an unreadable schema version") from None
        if version > SCHEMA_VERSION:
            raise StateError(
                f"{self.path} was created by a newer House Hunter (schema {version}); "
                "update House Hunter to use it"
            )
        while version < SCHEMA_VERSION:
            upgrade = _UPGRADES.get(version)
            if upgrade is None:
                raise StateError(f"{self.path} has an unsupported schema version {version}")
            try:
                self._db.executescript(upgrade)
            except sqlite3.Error:
                if self._db.in_transaction:
                    self._db.rollback()
                raise
            version += 1
            tables = {
                r[0] for r in self._db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        if not _TABLES <= tables:
            missing = ", ".join(sorted(_TABLES - tables))
            raise StateError(f"{self.path} is incomplete (missing tables: {missing})")

    # -- search mode ------------------------------------------------------------

    def claim_mode(self, mode: str) -> None:
        """Bind this database to one search mode (rent or buy) on the first run.

        A database that holds another mode's listings is refused: its prices
        and references would mix two kinds of ad. A database created before
        the key existed belongs to the kind of price its listings state."""
        row = self._db.execute("SELECT value FROM meta WHERE key = 'search_mode'").fetchone()
        held = row[0] if row is not None else self._mode_of_listings()
        if held is None or (row is None and held == mode):
            with self._tx() as db:
                db.execute("INSERT INTO meta (key, value) VALUES ('search_mode', ?)", (mode,))
            return
        if held != mode:
            raise StateError(
                f"this data_dir holds a {held} search; use another data_dir for a {mode} search"
            )

    def _mode_of_listings(self) -> str | None:
        """rent or buy, from the first listing that states a price; None when none does."""
        for (data,) in self._db.execute("SELECT data FROM listings"):
            listing = json.loads(data)
            if listing.get("rent") is not None:
                return "rent"
            if listing.get("sale_price") is not None:
                return "buy"
        return None

    # -- runs ---------------------------------------------------------------

    def start_run(self, source: str) -> int:
        if not isinstance(source, str) or not source.strip() or ":" in source:
            raise StateError(f"invalid source name {source!r}")
        with self._tx() as db:
            cur = db.execute(
                "INSERT INTO runs (source, started_at) VALUES (?, ?)", (source, self._stamp())
            )
        return int(cur.lastrowid)

    def _open_run(self, run_id: int) -> sqlite3.Row:
        run = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if run is None:
            raise StateError(f"run {run_id} does not exist")
        if run["finished_at"] is not None:
            raise StateError(f"run {run_id} is already finished")
        return run

    def record(self, run_id: int, listing: Listing) -> Change:
        """Store one listing seen in an open run and say how it changed."""
        run = self._open_run(run_id)
        if listing.source != run["source"]:
            raise StateError(
                f"listing from '{listing.source}' recorded in a run of '{run['source']}'"
            )
        now = self._stamp()
        data = listing.to_dict()
        prices = listing.prices()
        with self._tx() as db:
            seen = db.execute(
                "SELECT kind, prices, previous_prices FROM observations "
                "WHERE run_id = ? AND key = ?",
                (run_id, listing.key),
            ).fetchone()
            if seen is not None:
                # Same ad on two result pages of one run: keep the first verdict.
                db.execute("UPDATE listings SET data = ? WHERE key = ?", (_json(data), listing.key))
                previous = (
                    _load(seen["previous_prices"], "price record")
                    if seen["previous_prices"]
                    else None
                )
                return Change(listing.key, ChangeKind(seen["kind"]), previous, prices)

            old = db.execute("SELECT * FROM listings WHERE key = ?", (listing.key,)).fetchone()
            previous_prices = None
            if old is None:
                kind = ChangeKind.NEW
                db.execute(
                    "INSERT INTO listings (key, source, data, status, first_seen, last_seen, "
                    "last_run_id) VALUES (?, ?, ?, 'active', ?, ?, ?)",
                    (listing.key, listing.source, _json(data), now, now, run_id),
                )
            else:
                old_data = _load(old["data"], "listing")
                if not isinstance(old_data, dict):
                    raise StateError(f"the state database has an invalid listing {listing.key}")
                previous_prices = {k: old_data.get(k) for k in PRICE_FIELDS}
                if old["status"] == "gone":
                    kind = ChangeKind.REAPPEARED
                elif previous_prices != prices:
                    kind = ChangeKind.PRICE_CHANGED
                elif _without_prices(old_data) != _without_prices(data):
                    kind = ChangeKind.CHANGED
                else:
                    kind = ChangeKind.UNCHANGED
                db.execute(
                    "UPDATE listings SET data = ?, status = 'active', last_seen = ?, "
                    "last_run_id = ?, gone_at = NULL WHERE key = ?",
                    (_json(data), now, run_id, listing.key),
                )
            db.execute(
                "INSERT INTO observations (run_id, key, observed_at, kind, prices, "
                "previous_prices) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    listing.key,
                    now,
                    kind.value,
                    _json(prices),
                    _json(previous_prices) if previous_prices is not None else None,
                ),
            )
        return Change(listing.key, kind, previous_prices, prices)

    def finish_run(self, run_id: int, *, complete: bool, note: str = "") -> RunSummary:
        """Close a run. Only a complete run marks unseen listings of its source as gone.

        A run declared complete that saw no listing at all marks nothing either:
        an empty result is more likely a changed page layout than a site with
        every ad removed at once."""
        run = self._open_run(run_id)
        now = self._stamp()
        with self._tx() as db:
            gone: list[str] = []
            seen = db.execute(
                "SELECT COUNT(*) FROM observations WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            if complete and not seen:
                note = "; ".join(filter(None, [note, "no listing seen, nothing marked gone"]))
            if complete and seen:
                gone = [
                    r[0]
                    for r in db.execute(
                        "SELECT key FROM listings WHERE source = ? AND status = 'active' "
                        "AND key NOT IN (SELECT key FROM observations WHERE run_id = ?) "
                        "ORDER BY key",
                        (run["source"], run_id),
                    )
                ]
                db.executemany(
                    "UPDATE listings SET status = 'gone', gone_at = ? WHERE key = ?",
                    [(now, k) for k in gone],
                )
            counts = {kind.value: 0 for kind in ChangeKind}
            for row in db.execute(
                "SELECT kind, COUNT(*) FROM observations WHERE run_id = ? GROUP BY kind",
                (run_id,),
            ):
                counts[row[0]] = row[1]
            counts["gone"] = len(gone)
            db.execute(
                "UPDATE runs SET finished_at = ?, complete = ?, note = ?, counts = ? WHERE id = ?",
                (now, int(bool(complete)), note, _json({"counts": counts, "gone": gone}), run_id),
            )
        return self.run(run_id)

    def run(self, run_id: int) -> RunSummary:
        row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise StateError(f"run {run_id} does not exist")
        stored = _load(row["counts"], "run summary") if row["counts"] else {}
        if not isinstance(stored, dict):
            raise StateError(f"the state database has an unreadable run summary for run {run_id}")
        return RunSummary(
            run_id=row["id"],
            source=row["source"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            complete=None if row["complete"] is None else bool(row["complete"]),
            note=row["note"],
            counts=dict(stored.get("counts", {})),
            gone=tuple(stored.get("gone", ())),
        )

    def runs(self, limit: int = 20) -> list[RunSummary]:
        ids = [
            r[0] for r in self._db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT ?", (limit,))
        ]
        return [self.run(i) for i in ids]

    # -- listings -----------------------------------------------------------

    def get(self, key: str) -> Listing | None:
        row = self._db.execute("SELECT data FROM listings WHERE key = ?", (key,)).fetchone()
        return _listing(row[0]) if row else None

    def status(self, key: str) -> str | None:
        row = self._db.execute("SELECT status FROM listings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def active(self, source: str | None = None) -> list[Listing]:
        sql = "SELECT data FROM listings WHERE status = 'active'"
        args: tuple[Any, ...] = ()
        if source is not None:
            sql += " AND source = ?"
            args = (source,)
        rows = self._db.execute(sql + " ORDER BY key", args)
        return [_listing(r[0]) for r in rows]

    def count(self, status: str = "active") -> int:
        return self._db.execute(
            "SELECT COUNT(*) FROM listings WHERE status = ?", (status,)
        ).fetchone()[0]

    # -- listing pages (stage 3) -----------------------------------------------

    def save_details(
        self,
        key: str,
        *,
        removed: bool,
        description: str | None,
        site_features: list[str] | tuple[str, ...],
        features: dict[str, Any],
        page_listing: Listing | None,
    ) -> None:
        """Store what a listing page said. A page that says the listing is no
        longer offered marks it gone: the site states it, nothing is inferred."""
        now = self._stamp()
        with self._tx() as db:
            if db.execute("SELECT 1 FROM listings WHERE key = ?", (key,)).fetchone() is None:
                raise StateError(f"no listing {key} in the state database")
            db.execute(
                "INSERT OR REPLACE INTO details (key, read_at, removed, description, "
                "site_features, features, page_listing) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    now,
                    int(bool(removed)),
                    description,
                    _json(list(site_features)),
                    _json(features),
                    _json(page_listing.to_dict()) if page_listing is not None else None,
                ),
            )
            if removed:
                db.execute(
                    "UPDATE listings SET status = 'gone', gone_at = ? "
                    "WHERE key = ? AND status = 'active'",
                    (now, key),
                )

    def details(self, key: str) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM details WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return {
            "key": row["key"],
            "read_at": row["read_at"],
            "removed": bool(row["removed"]),
            "description": row["description"],
            "site_features": _load(row["site_features"], "listing page"),
            "features": _load(row["features"], "listing page"),
            "page_listing": _listing(row["page_listing"]) if row["page_listing"] else None,
        }

    def keys_to_read(self, source: str, read_before: str) -> list[str]:
        """Active listings of a source never read, or last read before
        ``read_before`` (an ISO timestamp), oldest first."""
        rows = self._db.execute(
            "SELECT l.key FROM listings l LEFT JOIN details d ON d.key = l.key "
            "WHERE l.source = ? AND l.status = 'active' "
            "AND (d.key IS NULL OR d.read_at < ? OR d.removed = 1) "
            "ORDER BY d.read_at IS NOT NULL, d.read_at, l.key",
            (source, read_before),
        )
        return [r[0] for r in rows]

    # -- groups (stage 4) ------------------------------------------------------

    def replace_groups(self, groups: list[tuple[tuple[str, ...], str, tuple[str, ...]]]) -> None:
        """Replace every group: (member keys, building id, reasons). The group id
        is its smallest key."""
        now = self._stamp()
        with self._tx() as db:
            db.execute("DELETE FROM groups")
            for keys, building, reasons in groups:
                group_id = min(keys)
                db.executemany(
                    "INSERT INTO groups (key, group_id, building, reasons, computed_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [(k, group_id, building, _json(list(reasons)), now) for k in keys],
                )

    def groups(self) -> list[dict[str, Any]]:
        """Every group of active listings: {"id", "keys", "building", "reasons",
        "computed_at"}. Listings gone since the last dedup are left out."""
        found: dict[str, dict[str, Any]] = {}
        for row in self._db.execute(
            "SELECT g.* FROM groups g JOIN listings l ON l.key = g.key "
            "WHERE l.status = 'active' ORDER BY g.group_id, g.key"
        ):
            entry = found.setdefault(
                row["group_id"],
                {
                    "id": row["group_id"],
                    "keys": [],
                    "building": row["building"],
                    "reasons": _load(row["reasons"], "group"),
                    "computed_at": row["computed_at"],
                },
            )
            entry["keys"].append(row["key"])
        return list(found.values())

    # -- places (stage 5) --------------------------------------------------------

    def save_location(
        self,
        key: str,
        lat: float | None,
        lon: float | None,
        neighborhood: str | None,
        *,
        basis: str = "",
    ) -> None:
        """Where a listing is, and what that was computed from. Another point clears
        the flood distances of the old one."""
        old = self.location(key)
        with self._tx() as db:
            if old and (old["lat"], old["lon"]) != (lat, lon):
                db.execute("DELETE FROM flood WHERE key = ?", (key,))
            db.execute(
                "INSERT OR REPLACE INTO locations "
                "(key, lat, lon, neighborhood, located_at, basis) VALUES (?, ?, ?, ?, ?, ?)",
                (key, lat, lon, neighborhood, self._stamp(), basis),
            )

    def location(self, key: str) -> dict[str, Any] | None:
        row = self._db.execute("SELECT * FROM locations WHERE key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def save_flood(
        self,
        key: str,
        distances: Mapping[str, float | None],
        bases: Mapping[str, str] | None = None,
    ) -> None:
        """Distances in meters to each flood layer (None: farther than measured), and
        what each was computed from. An empty mapping clears them (unknown). Replaces
        the previous ones."""
        now, bases = self._stamp(), bases or {}
        with self._tx() as db:
            db.execute("DELETE FROM flood WHERE key = ?", (key,))
            db.executemany(
                "INSERT INTO flood (key, layer, distance_m, computed_at, basis) "
                "VALUES (?, ?, ?, ?, ?)",
                [(key, layer, d, now, bases.get(layer, "")) for layer, d in distances.items()],
            )

    def flood_layers(self) -> set[str]:
        """The flood maps with at least one stored distance."""
        return {row["layer"] for row in self._db.execute("SELECT DISTINCT layer FROM flood")}

    def flood(self, key: str) -> dict[str, float | None]:
        rows = self._db.execute("SELECT layer, distance_m FROM flood WHERE key = ?", (key,))
        return {r[0]: r[1] for r in rows}

    def flood_from(self, key: str, bases: Mapping[str, str]) -> dict[str, float | None]:
        """The stored distances computed from exactly these ``bases``, {layer: basis}."""
        rows = self._db.execute("SELECT layer, distance_m, basis FROM flood WHERE key = ?", (key,))
        return {r[0]: r[1] for r in rows if r[2] and r[2] == bases.get(r[0])}

    def replace_transit(self, rows: dict[str, dict[str, dict[str, Any]]]) -> None:
        """Replace every direct line: {listing key: {place name: data}}."""
        now = self._stamp()
        with self._tx() as db:
            db.execute("DELETE FROM transit")
            db.executemany(
                "INSERT INTO transit (key, place, data, computed_at) VALUES (?, ?, ?, ?)",
                [
                    (key, place, json.dumps(data, ensure_ascii=False), now)
                    for key, places in rows.items()
                    for place, data in places.items()
                ],
            )

    def transit(self, key: str) -> dict[str, dict[str, Any]]:
        rows = self._db.execute("SELECT place, data FROM transit WHERE key = ?", (key,))
        return {r[0]: json.loads(r[1]) for r in rows}

    # -- price references (stage 2b) -----------------------------------------------

    def replace_price_references(self, rows: list[dict[str, Any]]) -> None:
        """Replace every reference. Each row has "neighborhood_key", "name",
        "price_per_m2", "samples", "low" and "high"."""
        now = self._stamp()
        with self._tx() as db:
            db.execute("DELETE FROM price_references")
            db.executemany(
                "INSERT INTO price_references (neighborhood_key, name, price_per_m2, samples, "
                "low, high, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["neighborhood_key"],
                        r["name"],
                        float(r["price_per_m2"]),
                        int(r["samples"]),
                        float(r["low"]),
                        float(r["high"]),
                        now,
                    )
                    for r in rows
                ],
            )

    def price_references(self) -> dict[str, dict[str, Any]]:
        """Stored references keyed by neighborhood key (see places.name_key)."""
        out: dict[str, dict[str, Any]] = {}
        for row in self._db.execute("SELECT * FROM price_references ORDER BY neighborhood_key"):
            out[row["neighborhood_key"]] = dict(row)
        return out

    # -- results (stage 6) ------------------------------------------------------

    def replace_results(self, results: list[dict[str, Any]]) -> None:
        """Replace every result. Each has "group_id", "key", "position" and any
        other JSON fields, stored as they are."""
        now = self._stamp()
        with self._tx() as db:
            db.execute("DELETE FROM results")
            db.executemany(
                "INSERT INTO results (group_id, key, position, data, computed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [(r["group_id"], r["key"], int(r["position"]), _json(r), now) for r in results],
            )

    def results(self) -> list[dict[str, Any]]:
        """Every stored result, in ranking order, with "computed_at"."""
        out = []
        for row in self._db.execute("SELECT data, computed_at FROM results ORDER BY position"):
            entry = _load(row[0], "result")
            if not isinstance(entry, dict):
                raise StateError("the state database has an unreadable result")
            entry["computed_at"] = row[1]
            out.append(entry)
        return out

    def price_history(self, key: str) -> list[tuple[str, dict[str, float | None]]]:
        """Observed prices over time, one entry per change (first sighting included)."""
        out: list[tuple[str, dict[str, float | None]]] = []
        for row in self._db.execute(
            "SELECT observed_at, prices FROM observations WHERE key = ? ORDER BY run_id", (key,)
        ):
            prices = _load(row[1], "price record")
            if not out or out[-1][1] != prices:
                out.append((row[0], prices))
        return out
