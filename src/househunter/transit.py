"""Single-vehicle transit access from a GTFS feed, for any city.

For a home point and a destination point, tells whether one vehicle, with no
transfer, links them within walking limits, and estimates the door-to-door
minutes. The feed is read from its zip file and streamed: only the stop times of
the trips of the reference day are held. Standard library only.

Every walk and ride figure is an estimate, not a measurement: walking is the
straight-line distance times WALK_DETOUR_FACTOR, and a ride without stated times
is estimated from the straight distance between stops.
"""

from __future__ import annotations

import csv
import io
import math
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from operator import itemgetter
from pathlib import Path

from househunter.geo import EARTH_RADIUS_M

# Straight-line metres become walking metres: streets are not straight.
WALK_DETOUR_FACTOR = 1.25
# Walking speed in metres per minute (80 m/min is about 4.8 km/h).
WALK_SPEED_M_PER_MIN = 80.0
# A ride without usable stated times: straight distance * this detour, at the bus speed below.
FALLBACK_RIDE_DETOUR_FACTOR = 1.2
FALLBACK_BUS_SPEED_KMH = 17.0
# Stated times that need more than this average straight-line speed are wrong (some feeds
# print the same time at the first and the last stop): that trip's times are not used.
MAX_STATED_SPEED_KMH = 60.0
# The average wait is half the average headway over a service day of this many minutes.
SERVICE_DAY_MIN = 16 * 60
# The wait is clamped to this range, in minutes.
MIN_WAIT_MIN = 1
MAX_WAIT_MIN = 20
# The reference day is a Tuesday, Wednesday or Thursday (Monday is 0), looked for this far ahead.
REFERENCE_WEEKDAYS = (1, 2, 3)
LOOKAHEAD_DAYS = 60
# Side of a grid cell in degrees (about 1.1 km of latitude); the grid only finds nearby stops.
GRID_CELL_DEG = 0.01

_M_PER_DEG = EARTH_RADIUS_M * math.pi / 180.0
_FALLBACK_BUS_M_PER_MIN = FALLBACK_BUS_SPEED_KMH * 1000.0 / 60.0
_REQUIRED_FILES = ("stops.txt", "routes.txt", "trips.txt", "stop_times.txt")
_CALENDAR_FILES = ("calendar.txt", "calendar_dates.txt")
_WEEKDAY_COLUMNS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


class TransitError(Exception):
    """A feed that cannot be read, or a request that cannot be answered."""


@dataclass(frozen=True)
class Option:
    """One way to go by a single vehicle, from near home to near the place."""

    route: str  # route_short_name, else route_long_name, else route_id
    stop: str  # boarding stop name
    walk_m: int  # estimated walk, home -> boarding stop
    walk_end_m: int  # estimated walk, alighting stop -> place
    ride_min: int
    wait_min: int
    total_min: int
    departures: int  # vehicles of the route at the boarding stop towards the place, that day


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance in metres on a sphere of radius EARTH_RADIUS_M."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = phi2 - phi1
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _check_point(lat: float, lon: float) -> None:
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise TransitError(f"not a valid point: {lat}, {lon}")


def _check_walk(max_walk_m: float) -> None:
    if not (math.isfinite(max_walk_m) and max_walk_m >= 0):
        raise TransitError(f"max_walk_m must be a number >= 0, not {max_walk_m}")


def _wait_min(departures: int) -> int:
    """Half the average headway over the service day, in whole minutes, within the clamp."""
    return max(MIN_WAIT_MIN, min(MAX_WAIT_MIN, round(SERVICE_DAY_MIN / (2 * departures))))


def _cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index].strip()


def _float(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _parse_time(text: str) -> int | None:
    """Seconds after midnight of a GTFS time such as "08:05:00" or "25:10:00".

    None when the text is blank or malformed; hours may exceed 23.
    """
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 3:
        return None
    try:
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return None
    if min(hours, minutes, seconds) < 0 or minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _gtfs_date(text: str) -> date:
    try:
        return datetime.strptime(text, "%Y%m%d").date()
    except ValueError:
        raise TransitError(f"not a GTFS date (YYYYMMDD): {text!r}") from None


@contextmanager
def _open_csv(
    zf: zipfile.ZipFile, member: str, required: tuple[str, ...]
) -> Iterator[tuple[dict[str, int], Iterator[list[str]]]]:
    """Column index by name, and the rows of a member; UTF-8 with or without BOM."""
    with zf.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
        try:
            reader = csv.reader(text)
            try:
                header = next(reader)
            except StopIteration:
                raise TransitError(f"{member} is empty") from None
            cols = {name.strip(): i for i, name in enumerate(header)}
            missing = [column for column in required if column not in cols]
            if missing:
                raise TransitError(f"{member} has no column {', '.join(missing)}")
            yield cols, reader
        finally:
            text.close()


def _locate(names: list[str]) -> dict[str, str]:
    """Member names of the GTFS files, keyed by lower-case base name.

    Taken from the shallowest folder of the zip that has every required file and at
    least one calendar file.
    """
    folders: dict[str, dict[str, str]] = {}
    for name in names:
        if name.endswith("/"):
            continue
        folder, _, base = name.rpartition("/")
        folders.setdefault(folder, {}).setdefault(base.lower(), name)

    def depth(folder: str) -> tuple[int, str]:
        return (folder.count("/") + 1 if folder else 0, folder)

    for folder in sorted(folders, key=depth):
        files = folders[folder]
        if all(f in files for f in _REQUIRED_FILES) and any(f in files for f in _CALENDAR_FILES):
            return files
    best = max(
        folders.values(),
        key=lambda files: sum(f in files for f in (*_REQUIRED_FILES, *_CALENDAR_FILES)),
        default={},
    )
    missing = [f for f in _REQUIRED_FILES if f not in best]
    if not any(f in best for f in _CALENDAR_FILES):
        missing.append("calendar.txt or calendar_dates.txt")
    raise TransitError(f"the zip has no GTFS files, missing: {', '.join(missing)}")


def _runs(
    service: str,
    day: date,
    calendar: dict[str, tuple[date, date, tuple[bool, ...]]],
    exceptions: dict[str, dict[date, int]],
) -> bool:
    """Whether a service runs on a day: calendar_dates overrides the weekly calendar."""
    kind = exceptions.get(service, {}).get(day)
    if kind == 1:
        return True
    if kind == 2:
        return False
    entry = calendar.get(service)
    return entry is not None and entry[0] <= day <= entry[1] and entry[2][day.weekday()]


def _days(first: date, last: date) -> Iterator[date]:
    for n in range((last - first).days + 1):
        day = first + timedelta(days=n)
        if day.weekday() in REFERENCE_WEEKDAYS:
            yield day


class _Pattern:
    """The trips of one route with one stop sequence: one vehicle line, many departures."""

    __slots__ = ("route", "stops", "dep", "arr", "departures", "stated", "candidates")

    def __init__(self, route: str, stops: tuple[int, ...]) -> None:
        self.route = route
        self.stops = stops  # stop indices, in stop order (a stop may repeat in a loop)
        self.dep: tuple[int | None, ...] = ()  # stated times of the representative trip
        self.arr: tuple[int | None, ...] = ()
        self.departures = 0
        self.stated = 0  # stops with a stated time in the representative trip
        # (stops with a stated time, seconds from first to last, arrivals, departures) per trip
        self.candidates: list[tuple[int, int, tuple[int | None, ...], tuple[int | None, ...]]] = []

    def add_trip(self, arr: tuple[int | None, ...], dep: tuple[int | None, ...]) -> None:
        in_order = [t for pair in zip(arr, dep, strict=True) for t in pair if t is not None]
        if any(b < a for a, b in zip(in_order, in_order[1:], strict=False)):
            return  # a stop before the previous one: the times are wrong
        times = [d if d is not None else a for a, d in zip(arr, dep, strict=True)]
        known = [t for t in times if t is not None]
        if len(known) >= 2:
            self.candidates.append((len(known), known[-1] - known[0], arr, dep))

    def choose_times(self, cum: list[float]) -> None:
        """Take the times of the trip of median duration, among the trips with the
        most stated times whose speed is possible. None: rides are estimated."""
        possible = []
        for count, seconds, arr, dep in self.candidates:
            stated = [k for k in range(len(arr)) if arr[k] is not None or dep[k] is not None]
            metres = cum[stated[-1]] - cum[stated[0]]
            if seconds > 0 and metres / seconds * 3.6 <= MAX_STATED_SPEED_KMH:
                possible.append((count, seconds, arr, dep))
        self.candidates = []
        if not possible:
            return
        most = max(c[0] for c in possible)

        def order(trip: tuple) -> tuple:
            # Then by the times themselves, so the row order of the file never decides.
            _, seconds, arr, dep = trip
            return seconds, [-1 if t is None else t for t in (*arr, *dep)]

        best = sorted((c for c in possible if c[0] == most), key=order)
        self.stated, _, self.arr, self.dep = best[(len(best) - 1) // 2]


def _fill(values: tuple[int | None, ...], cum: list[float]) -> list[float | None]:
    """Blank values between two stated ones, interpolated by cumulative distance."""
    out: list[float | None] = [None if v is None else float(v) for v in values]
    anchors = [(k, v) for k, v in enumerate(values) if v is not None]
    for (a, ta), (b, tb) in zip(anchors, anchors[1:], strict=False):
        span = cum[b] - cum[a]
        for k in range(a + 1, b):
            frac = (cum[k] - cum[a]) / span if span > 0 else (k - a) / (b - a)
            out[k] = ta + (tb - ta) * frac
    return out


def _timing(
    pattern: _Pattern, cum: list[float]
) -> tuple[list[float | None], list[float | None]] | None:
    """Departure and arrival seconds of each stop of a pattern, or None when it has too few
    stated times (rides are then estimated from distance).

    A stop without a stated departure uses its arrival, and the reverse; a stop with
    neither is interpolated between the stated stops around it.
    """
    if pattern.stated < 2:
        return None
    base = tuple(d if d is not None else a for d, a in zip(pattern.dep, pattern.arr, strict=True))
    filled = _fill(base, cum)
    dep_s = [d if d is not None else f for d, f in zip(pattern.dep, filled, strict=True)]
    arr_s = [a if a is not None else f for a, f in zip(pattern.arr, filled, strict=True)]
    return dep_s, arr_s


def _ride_min(
    i: int,
    j: int,
    cum: list[float],
    timing: tuple[list[float | None], list[float | None]] | None,
) -> int:
    """Whole minutes riding from stop position i to position j (j > i), at least 1."""
    if timing is not None:
        dep_s, arr_s = timing
        dep = dep_s[i]
        arr = arr_s[j]
        if dep is not None and arr is not None:
            return max(1, round((arr - dep) / 60))
    metres = cum[j] - cum[i]
    return max(1, round(metres * FALLBACK_RIDE_DETOUR_FACTOR / _FALLBACK_BUS_M_PER_MIN))


@dataclass(frozen=True)
class _Link:
    """Best way from one boarding stop by one route, to any stop near the place."""

    route: str  # route id
    route_name: str
    stop_name: str
    ride_min: int
    walk_end_m: float
    departures: int
    wait_min: int
    score: float  # ride_min + walk_end_m / WALK_SPEED_M_PER_MIN, for choosing


class Feed:
    """A GTFS feed reduced to the vehicle patterns that run on one reference day."""

    def __init__(
        self,
        reference_day: date,
        stop_names: list[str],
        stop_lat: list[float],
        stop_lon: list[float],
        route_names: dict[str, str],
        patterns: list[_Pattern],
    ) -> None:
        self.reference_day = reference_day
        self._stop_names = stop_names
        self._lat = stop_lat
        self._lon = stop_lon
        self._route_names = route_names
        self._patterns = patterns
        self._grid: dict[tuple[int, int], list[int]] = {}
        for index, (lat, lon) in enumerate(zip(stop_lat, stop_lon, strict=True)):
            self._grid.setdefault(self._cell_of(lat, lon), []).append(index)
        self._stop_patterns: dict[int, list[int]] = {}
        for pi, pattern in enumerate(patterns):
            for stop in set(pattern.stops):
                self._stop_patterns.setdefault(stop, []).append(pi)

    @staticmethod
    def _cell_of(lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / GRID_CELL_DEG), math.floor(lon / GRID_CELL_DEG)

    @classmethod
    def load(cls, path: str | Path, day: date | None = None) -> Feed:
        """Read a GTFS zip. day: the reference day; None picks it from the feed (see module doc)."""
        try:
            zf = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as exc:
            raise TransitError(f"{path} is not a readable zip file: {exc}") from exc
        with zf:
            try:
                return _build(zf, day)
            except (UnicodeDecodeError, csv.Error) as exc:
                raise TransitError(f"{path}: the GTFS text cannot be read: {exc}") from exc
            # Damaged, cut or encrypted data shows up only while it is read.
            except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
                raise TransitError(f"cannot read {path}: {exc}") from exc

    def _near(self, lat: float, lon: float, max_walk_m: float) -> dict[int, float]:
        """Stops whose estimated walk from the point is at most max_walk_m, with that walk."""
        radius = max_walk_m / WALK_DETOUR_FACTOR * 1.001
        dlat = radius / _M_PER_DEG
        cos_lat = math.cos(math.radians(min(abs(lat) + dlat, 89.0)))
        dlon = radius / (_M_PER_DEG * cos_lat)
        i0, j0 = self._cell_of(lat - dlat, lon - dlon)
        i1, j1 = self._cell_of(lat + dlat, lon + dlon)
        found: dict[int, float] = {}
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                for stop in self._grid.get((i, j), ()):
                    walk = haversine_m(lat, lon, self._lat[stop], self._lon[stop])
                    walk *= WALK_DETOUR_FACTOR
                    if walk <= max_walk_m:
                        found[stop] = walk
        return found

    def _cumulative_m(self, stops: tuple[int, ...]) -> list[float]:
        cum = [0.0]
        for a, b in zip(stops, stops[1:], strict=False):
            step = haversine_m(self._lat[a], self._lon[a], self._lat[b], self._lon[b])
            cum.append(cum[-1] + step)
        return cum

    def to_place(self, lat: float, lon: float, max_walk_m: float) -> PlaceAccess:
        """Precompute, for a destination, the routes that reach it with no transfer.

        Stops within max_walk_m of the place are the alighting stops. An empty
        PlaceAccess means no single vehicle reaches the place.
        """
        _check_point(lat, lon)
        _check_walk(max_walk_m)
        reach = self._near(lat, lon, max_walk_m)
        touched: set[int] = set()
        for stop in reach:
            touched.update(self._stop_patterns.get(stop, ()))

        best: dict[tuple[str, int], tuple[float, int, float]] = {}
        departures: dict[tuple[str, int], int] = {}
        for pi in touched:
            pattern = self._patterns[pi]
            cum = self._cumulative_m(pattern.stops)
            timing = _timing(pattern, cum)
            reach_pos = [j for j, stop in enumerate(pattern.stops) if stop in reach]
            counted: set[int] = set()
            for i, stop in enumerate(pattern.stops):
                choice: tuple[float, int, float] | None = None
                for j in reach_pos:
                    if j <= i:
                        continue  # the vehicle must be boarded before it is left
                    ride = _ride_min(i, j, cum, timing)
                    walk_end = reach[pattern.stops[j]]
                    score = ride + walk_end / WALK_SPEED_M_PER_MIN
                    if choice is None or score < choice[0]:
                        choice = (score, ride, walk_end)
                if choice is None:
                    continue
                key = (pattern.route, stop)
                if stop not in counted:
                    counted.add(stop)
                    departures[key] = departures.get(key, 0) + pattern.departures
                current = best.get(key)
                if current is None or choice[0] < current[0]:
                    best[key] = choice

        links: dict[int, list[_Link]] = {}
        for (route, stop), (score, ride, walk_end) in best.items():
            count = departures[(route, stop)]
            link = _Link(
                route=route,
                route_name=self._route_names.get(route, route),
                stop_name=self._stop_names[stop],
                ride_min=ride,
                walk_end_m=walk_end,
                departures=count,
                wait_min=_wait_min(count),
                score=score,
            )
            links.setdefault(stop, []).append(link)
        return PlaceAccess(self, links)


class PlaceAccess:
    """The single-vehicle links that reach one destination point."""

    def __init__(self, feed: Feed, links: dict[int, list[_Link]]) -> None:
        self._feed = feed
        self._links = links

    def options(self, lat: float, lon: float, max_walk_m: float, limit: int = 5) -> list[Option]:
        """Best ways from a home point, one per route, by total minutes.

        Empty when no stop is within max_walk_m of home or no route links them.
        """
        _check_point(lat, lon)
        _check_walk(max_walk_m)
        near = self._feed._near(lat, lon, max_walk_m)
        best: dict[str, tuple[tuple[float, float, str], Option]] = {}
        for stop, walk_home in near.items():
            for link in self._links.get(stop, ()):
                total = walk_home / WALK_SPEED_M_PER_MIN + link.wait_min + link.score
                # Ties: the shorter walk, then the stop's name.
                rank = (total, walk_home, link.stop_name)
                current = best.get(link.route)
                if current is None or rank < current[0]:
                    option = Option(
                        route=link.route_name,
                        stop=link.stop_name,
                        walk_m=round(walk_home),
                        walk_end_m=round(link.walk_end_m),
                        ride_min=link.ride_min,
                        wait_min=link.wait_min,
                        total_min=round(total),
                        departures=link.departures,
                    )
                    best[link.route] = (rank, option)
        ranked = sorted(best.values(), key=lambda item: (item[0], item[1].route, item[1].stop))
        return [option for _, option in ranked[: max(0, limit)]]


def _build(zf: zipfile.ZipFile, day: date | None) -> Feed:
    files = _locate(zf.namelist())

    stop_index: dict[str, int] = {}
    stop_names: list[str] = []
    stop_lat: list[float] = []
    stop_lon: list[float] = []
    with _open_csv(zf, files["stops.txt"], ("stop_id", "stop_lat", "stop_lon")) as (cols, rows):
        name_col = cols.get("stop_name")
        for row in rows:
            sid = _cell(row, cols["stop_id"])
            if not sid or sid in stop_index:
                continue
            lat = _float(_cell(row, cols["stop_lat"]))
            lon = _float(_cell(row, cols["stop_lon"]))
            # Blank or zero coordinates are missing data, not a place on the map.
            if lat is None or lon is None or lat == 0 or lon == 0:
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            stop_index[sid] = len(stop_names)
            stop_names.append(_cell(row, name_col) or sid)
            stop_lat.append(lat)
            stop_lon.append(lon)

    route_names: dict[str, str] = {}
    with _open_csv(zf, files["routes.txt"], ("route_id",)) as (cols, rows):
        short_col = cols.get("route_short_name")
        long_col = cols.get("route_long_name")
        for row in rows:
            rid = _cell(row, cols["route_id"])
            if rid and rid not in route_names:
                name = _cell(row, short_col) or _cell(row, long_col) or rid
                route_names[rid] = name

    calendar: dict[str, tuple[date, date, tuple[bool, ...]]] = {}
    if "calendar.txt" in files:
        required = ("service_id", "start_date", "end_date", *_WEEKDAY_COLUMNS)
        with _open_csv(zf, files["calendar.txt"], required) as (cols, rows):
            for row in rows:
                sid = _cell(row, cols["service_id"])
                if not sid:
                    continue
                weekdays = tuple(_cell(row, cols[name]) == "1" for name in _WEEKDAY_COLUMNS)
                calendar[sid] = (
                    _gtfs_date(_cell(row, cols["start_date"])),
                    _gtfs_date(_cell(row, cols["end_date"])),
                    weekdays,
                )

    exceptions: dict[str, dict[date, int]] = {}
    if "calendar_dates.txt" in files:
        required = ("service_id", "date", "exception_type")
        with _open_csv(zf, files["calendar_dates.txt"], required) as (cols, rows):
            for row in rows:
                sid = _cell(row, cols["service_id"])
                kind = _int(_cell(row, cols["exception_type"]))
                if not sid or kind not in (1, 2):
                    continue
                exceptions.setdefault(sid, {})[_gtfs_date(_cell(row, cols["date"]))] = kind

    trip_route: dict[str, str] = {}
    trip_service: dict[str, str] = {}
    service_trips: Counter[str] = Counter()
    with _open_csv(zf, files["trips.txt"], ("trip_id", "route_id", "service_id")) as (cols, rows):
        for row in rows:
            tid = _cell(row, cols["trip_id"])
            if not tid or tid in trip_route:
                continue
            trip_route[tid] = _cell(row, cols["route_id"])
            trip_service[tid] = _cell(row, cols["service_id"])
            service_trips[trip_service[tid]] += 1

    def active_services(d: date) -> set[str]:
        return {s for s in service_trips if _runs(s, d, calendar, exceptions)}

    def trips_on(d: date) -> int:
        return sum(service_trips[s] for s in active_services(d))

    if day is None:
        reference = _pick_reference_day(calendar, exceptions, trips_on)
    else:
        reference = day
    running = active_services(reference)
    active_trips = {tid: rid for tid, rid in trip_route.items() if trip_service[tid] in running}
    if not active_trips:
        raise TransitError(f"no trip runs on {reference.isoformat()} in this feed")

    trip_freq: dict[str, int] = {}
    if "frequencies.txt" in files:
        required = ("trip_id", "start_time", "end_time", "headway_secs")
        with _open_csv(zf, files["frequencies.txt"], required) as (cols, rows):
            for row in rows:
                tid = _cell(row, cols["trip_id"])
                if tid not in active_trips:
                    continue
                start = _parse_time(_cell(row, cols["start_time"]))
                end = _parse_time(_cell(row, cols["end_time"]))
                headway = _int(_cell(row, cols["headway_secs"]))
                if start is None or end is None or headway is None or headway <= 0:
                    continue
                count = max(0, -(-(end - start) // headway))  # the last one leaves before end
                trip_freq[tid] = trip_freq.get(tid, 0) + count

    trip_rows: dict[str, list[tuple[int, int, int | None, int | None]]] = {}
    required = ("trip_id", "stop_id", "stop_sequence", "arrival_time", "departure_time")
    with _open_csv(zf, files["stop_times.txt"], required) as (cols, rows):
        for row in rows:
            tid = _cell(row, cols["trip_id"])
            if tid not in active_trips:
                continue
            stop = stop_index.get(_cell(row, cols["stop_id"]))
            if stop is None:
                continue  # no usable coordinates: the stop cannot be boarded or left
            seq_text = _cell(row, cols["stop_sequence"])
            seq = _int(seq_text)
            if seq is None:
                raise TransitError(f"stop_sequence {seq_text!r} of trip {tid} is not an integer")
            arr = _parse_time(_cell(row, cols["arrival_time"]))
            dep = _parse_time(_cell(row, cols["departure_time"]))
            trip_rows.setdefault(tid, []).append((seq, stop, arr, dep))

    patterns: dict[tuple[str, tuple[int, ...]], _Pattern] = {}
    route_names = {rid: route_names.get(rid, rid) for rid in set(active_trips.values())}
    for tid, rows_ in trip_rows.items():
        rows_.sort(key=itemgetter(0))
        stops = tuple(row[1] for row in rows_)
        if len(stops) < 2:
            continue
        count = trip_freq[tid] if tid in trip_freq else 1
        if count == 0:
            continue
        route = active_trips[tid]
        key = (route, stops)
        pattern = patterns.get(key)
        if pattern is None:
            pattern = patterns[key] = _Pattern(route, stops)
        pattern.departures += count
        pattern.add_trip(tuple(row[2] for row in rows_), tuple(row[3] for row in rows_))
    trip_rows.clear()

    feed = Feed(reference, stop_names, stop_lat, stop_lon, route_names, list(patterns.values()))
    for pattern in patterns.values():
        pattern.choose_times(feed._cumulative_m(pattern.stops))
    return feed


def _pick_reference_day(
    calendar: dict[str, tuple[date, date, tuple[bool, ...]]],
    exceptions: dict[str, dict[date, int]],
    trips_on: Callable[[date], int],
) -> date:
    """The Tuesday, Wednesday or Thursday with the most trips.

    Looks in the LOOKAHEAD_DAYS from today first; when none runs there, in the last
    LOOKAHEAD_DAYS of the feed. Ties go to the earliest day.
    """
    dates = [d for start, end, _ in calendar.values() for d in (start, end)]
    dates += [d for kinds in exceptions.values() for d in kinds]
    if not dates:
        raise TransitError("the feed has no service dates")
    first, last = min(dates), max(dates)
    today = date.today()

    def best(days: Iterator[date]) -> date | None:
        winner: date | None = None
        winner_count = 0
        for day in days:
            count = trips_on(day)
            if count > winner_count:
                winner, winner_count = day, count
        return winner

    found = best(_days(max(first, today), min(last, today + timedelta(days=LOOKAHEAD_DAYS))))
    if found is None:
        found = best(_days(max(first, last - timedelta(days=LOOKAHEAD_DAYS)), last))
    if found is None:
        raise TransitError("no trip runs on a Tuesday, Wednesday or Thursday in this feed")
    return found
