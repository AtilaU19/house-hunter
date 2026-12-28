"""Reference price per m² by neighborhood, from a city's file of real sales.

A city publishes its property transfer tax records (ITBI or similar) as CSV, or
as a zip with one CSV. Each sale gives the price actually paid and the built
area, so the price per m² of comparable sales is a better reference than the
asking prices of listings. This module reads such a file as a stream and keeps
only the sales the user's rule accepts.

Nothing here knows a city: column names, accepted building types, the delimiter
and the encoding come in through ``SalesFormat`` (from the region file), and the
user's choice of comparable sales through ``SalesRule``.

Decisions, so the numbers can be checked:

- Medians are ``statistics.median``; quartiles are ``statistics.quantiles``
  with ``n=4, method="inclusive"`` (the same convention as NumPy's default).
  Both are rounded to 2 decimals. With a single sale, low and high equal it.
- Unit prices outside ``[median / 5, median * 5]`` of their neighborhood are
  dropped as data errors. The median used for this is computed on all the
  neighborhood's accepted sales, once; the reference is then computed on the
  survivors. ``min_samples`` is checked on the survivors.
- Two rows are duplicates only when every raw cell is equal (the configured
  columns are among them). Rows that differ in any other column, such as a
  registration number, are both counted.
- Numbers: the last of ``.`` and ``,`` is the decimal mark when both occur; the
  other one must group digits in threes. A single separator followed by exactly
  three digits (``1.234``, ``1,234``) is ambiguous and the row is skipped.
- Dates: ``YYYY-MM-DD`` or ``DD/MM/YYYY``, with an optional time. The window is
  ``[start, today]`` where ``start`` is ``today`` moved back ``months`` months,
  the day clamped to the end of the month.
"""

from __future__ import annotations

import calendar
import codecs
import csv
import io
import re
import statistics
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import TextIO

from househunter.places import name_key

# A unit price this many times away from the neighborhood median is a data error.
OUTLIER_FACTOR = 5.0
# A sale counts as the whole property only when at least this share was transferred.
FULL_SHARE_PERCENT = 99.0

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_BR_DATE = re.compile(r"(\d{2})/(\d{2})/(\d{4})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?")
_YEAR = re.compile(r"\d{4}")
_BOM = "\ufeff"


class SalesError(Exception):
    """A sales file, format or rule that cannot be used."""


@dataclass(frozen=True)
class SalesFormat:
    """How one city writes its sales file; comes from the region YAML."""

    price: str
    area: str
    neighborhood: str
    date: str
    paid_date: str | None = None  # rows with this column blank are ignored
    share: str | None = None  # % of the property transferred; only >= 99 counts
    kind: str | None = None  # column of the building type
    kinds: tuple[str, ...] = ()  # accepted values of `kind`, compared ignoring case/accents
    year_built: str | None = None
    # The file's spelling of a neighborhood -> its official name, for the names
    # name_key cannot match (cut or abbreviated by the city).
    names: Mapping[str, str] = field(default_factory=dict)
    delimiter: str = ";"
    encoding: str = "utf-8"


@dataclass(frozen=True)
class SalesRule:
    """The user's choice of comparable sales."""

    months: int = 18
    min_area_m2: float | None = None
    max_area_m2: float | None = None
    max_year_built: int | None = None
    min_samples: int = 5


@dataclass(frozen=True)
class Reference:
    neighborhood: str  # as written in the file (first seen)
    price_per_m2: float  # median, 2 decimals
    samples: int
    low: float  # first quartile
    high: float  # third quartile


_REQUIRED = ("price", "area", "neighborhood", "date")
_OPTIONAL_COLUMNS = ("paid_date", "share", "kind", "year_built")


def format_from_mapping(raw: Mapping) -> SalesFormat:
    """Build a SalesFormat from the mapping of a region file, checking its keys."""
    if not isinstance(raw, Mapping):
        raise SalesError("the sales format must be a mapping")
    known = {f.name for f in fields(SalesFormat)}
    unknown = sorted(str(key) for key in raw if key not in known)
    if unknown:
        raise SalesError(f"unknown sales format keys: {', '.join(unknown)}")
    missing = [key for key in _REQUIRED if key not in raw]
    if missing:
        raise SalesError(f"missing sales format keys: {', '.join(missing)}")

    values: dict[str, object] = {}
    for key, value in raw.items():
        if key == "kinds":
            if value is None:
                values[key] = ()
                continue
            if isinstance(value, str) or not all(isinstance(k, str) for k in value):
                raise SalesError("sales format 'kinds' must be a list of strings")
            values[key] = tuple(value)
        elif key == "names":
            values[key] = _names_from_mapping(value)
        elif value is None and key in _OPTIONAL_COLUMNS:
            values[key] = None
        elif not isinstance(value, str) or not value.strip():
            raise SalesError(f"sales format {key!r} must be a non-empty string")
        else:
            values[key] = value
    if len(str(values.get("delimiter", ";"))) != 1:
        raise SalesError("sales format 'delimiter' must be a single character")
    try:
        codecs.lookup(str(values.get("encoding", "utf-8")))
    except LookupError as exc:
        raise SalesError(f"unknown sales file encoding: {values['encoding']}") from exc
    return SalesFormat(**values)  # type: ignore[arg-type]


def _names_from_mapping(value: object) -> dict[str, str]:
    """{name_key(spelling in the file): official name}."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SalesError("sales format 'names' must map the file's names to official names")
    out: dict[str, str] = {}
    for written, official in value.items():
        if not isinstance(written, str) or not isinstance(official, str):
            raise SalesError("sales format 'names' must hold text on both sides")
        key = name_key(written)
        if not key or not name_key(official):
            raise SalesError("sales format 'names' must not hold empty names")
        if name_key(out.get(key, official)) != name_key(official):
            raise SalesError(f"sales format 'names' gives {written!r} two official names")
        out[key] = official.strip()
    return out


def parse_number(text: str) -> float | None:
    """A number written as ``1234.56`` or ``1.234,56``; None when absent or ambiguous."""
    s = text.strip()
    negative = s.startswith("-")
    if negative:
        s = s[1:]
    if not _NUMBER.fullmatch(s):
        return None
    seps = re.findall(r"[.,]", s)
    if not seps:
        value = s
    elif len(set(seps)) == 2:
        dec = seps[-1]
        thou = "," if dec == "." else "."
        whole, _, frac = s.rpartition(dec)
        if dec in whole or not _grouped_in_threes(whole, thou):
            return None
        value = whole.replace(thou, "") + "." + frac
    elif len(seps) == 1:
        whole, _, frac = s.partition(seps[0])
        if len(frac) == 3:  # 1.234 or 1,234: thousands or decimals, cannot tell
            return None
        value = whole + "." + frac
    else:
        if not _grouped_in_threes(s, seps[0]):
            return None
        value = s.replace(seps[0], "")
    number = float(value)
    return -number if negative else number


def _grouped_in_threes(text: str, sep: str) -> bool:
    head, *groups = text.split(sep)
    return 1 <= len(head) <= 3 and all(len(g) == 3 for g in groups)


def parse_date(text: str) -> date | None:
    """A date written YYYY-MM-DD or DD/MM/YYYY, with an optional time; None if invalid."""
    s = text.strip()
    match = _ISO_DATE.fullmatch(s)
    if match:
        year, month, day = (int(g) for g in match.groups())
    else:
        match = _BR_DATE.fullmatch(s)
        if not match:
            return None
        day, month, year = (int(g) for g in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _months_before(day: date, months: int) -> date:
    year, month0 = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@contextmanager
def _text_of(path: Path, encoding: str) -> Iterator[TextIO]:
    """The CSV text of a .csv file or of the single .csv inside a .zip."""
    try:
        if path.suffix.lower() == ".csv":
            with (
                path.open("rb") as raw,
                io.TextIOWrapper(raw, encoding=encoding, newline="") as text,
            ):
                yield text
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                members = [
                    m
                    for m in archive.infolist()
                    if not m.is_dir()
                    and m.filename.lower().endswith(".csv")
                    and not m.filename.rsplit("/", 1)[-1].startswith("._")  # macOS leftovers
                ]
                if len(members) != 1:
                    raise SalesError(
                        f"{path} must contain exactly one .csv file, found {len(members)}"
                    )
                with (
                    archive.open(members[0]) as raw,
                    io.TextIOWrapper(raw, encoding=encoding, newline="") as text,
                ):
                    yield text
        else:
            raise SalesError(f"{path}: expected a .csv or .zip file")
    # Damaged, cut or encrypted data shows up only while it is read.
    except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        raise SalesError(f"cannot read {path}: {exc}") from exc


@dataclass
class _Scan:
    """What a row is checked against: the format, the rule and the column positions."""

    fmt: SalesFormat
    rule: SalesRule
    start: date
    today: date
    kinds: frozenset[str]
    column: dict[str, int]

    def cell(self, row: list[str], name: str | None) -> str:
        if name is None:
            return ""
        index = self.column[name]
        return row[index] if index < len(row) else ""

    def sale(self, row: list[str]) -> tuple[str, float] | None:
        """(neighborhood as written, price per m²) when the row counts, else None."""
        fmt, rule = self.fmt, self.rule
        price = parse_number(self.cell(row, fmt.price))
        area = parse_number(self.cell(row, fmt.area))
        if price is None or area is None or price <= 0 or area <= 0:
            return None
        sold = parse_date(self.cell(row, fmt.date))
        if sold is None or not self.start <= sold <= self.today:
            return None
        if fmt.paid_date and not self.cell(row, fmt.paid_date).strip():
            return None
        if fmt.share:
            share = parse_number(self.cell(row, fmt.share))
            if share is None or share < FULL_SHARE_PERCENT:
                return None
        if fmt.kind and name_key(self.cell(row, fmt.kind)) not in self.kinds:
            return None
        if rule.min_area_m2 is not None and area < rule.min_area_m2:
            return None
        if rule.max_area_m2 is not None and area > rule.max_area_m2:
            return None
        if rule.max_year_built is not None:
            year = self.cell(row, fmt.year_built).strip()
            if not _YEAR.fullmatch(year) or not 0 < int(year) <= rule.max_year_built:
                return None
        neighborhood = self.cell(row, fmt.neighborhood).strip()
        key = name_key(neighborhood)
        if not key:
            return None
        return fmt.names.get(key, neighborhood), price / area


def _check_rule(fmt: SalesFormat, rule: SalesRule) -> None:
    if not isinstance(rule.months, int) or rule.months < 0:
        raise SalesError("the sales window 'months' must be a whole number, 0 or more")
    if not isinstance(rule.min_samples, int) or rule.min_samples < 1:
        raise SalesError("'min_samples' must be a whole number, 1 or more")
    if rule.min_area_m2 is not None and rule.max_area_m2 is not None:
        if rule.min_area_m2 > rule.max_area_m2:
            raise SalesError("'min_area_m2' is larger than 'max_area_m2'")
    if rule.max_year_built is not None and fmt.year_built is None:
        raise SalesError("the rule sets max_year_built but the format has no year_built column")
    if fmt.kind is not None and not fmt.kinds:
        raise SalesError("the format has a kind column but no accepted kinds")
    if fmt.kind is None and fmt.kinds:
        raise SalesError("the format lists kinds but has no kind column")


def _scan(
    path: Path,
    fmt: SalesFormat,
    scan_args: tuple[SalesRule, date, date],
    units: dict[str, list[float]],
    names: dict[str, str],
    seen: set[tuple[tuple[str, str], ...]],
) -> None:
    rule, start, today = scan_args
    with _text_of(path, fmt.encoding) as text:
        try:
            reader = csv.reader(text, delimiter=fmt.delimiter)
            header = [h.replace(_BOM, "").strip() for h in next(reader, [])]
            if not header:
                raise SalesError(f"{path} is empty")
            required = [fmt.price, fmt.area, fmt.neighborhood, fmt.date]
            required += [getattr(fmt, name) for name in _OPTIONAL_COLUMNS if getattr(fmt, name)]
            for column in required:
                if column not in header:
                    raise SalesError(f"{path} has no column {column!r}")
            scan = _Scan(
                fmt=fmt,
                rule=rule,
                start=start,
                today=today,
                kinds=frozenset(name_key(k) for k in fmt.kinds),
                column={name: header.index(name) for name in required},
            )
            for row in reader:
                if not row:
                    continue
                sale = scan.sale(row)
                if sale is None:
                    continue
                # By column name: two yearly files may order the columns differently.
                raw = tuple(sorted(zip(header, row, strict=False)))
                if raw in seen:  # the same sale listed twice: count it once
                    continue
                seen.add(raw)
                neighborhood, unit = sale
                key = name_key(neighborhood)
                units.setdefault(key, []).append(unit)
                names.setdefault(key, neighborhood)
        except (UnicodeDecodeError, csv.Error) as exc:
            raise SalesError(f"cannot read {path} as {fmt.encoding}: {exc}") from exc
        except LookupError as exc:
            raise SalesError(f"unknown sales file encoding: {fmt.encoding}") from exc


def references(
    paths: Iterable[Path], fmt: SalesFormat, rule: SalesRule, today: date
) -> dict[str, Reference]:
    """Reference price per m² for each neighborhood, keyed by ``name_key``."""
    _check_rule(fmt, rule)
    start = _months_before(today, rule.months)
    units: dict[str, list[float]] = {}
    names: dict[str, str] = {}
    seen: set[tuple[tuple[str, str], ...]] = set()
    for path in paths:
        _scan(Path(path), fmt, (rule, start, today), units, names, seen)

    result: dict[str, Reference] = {}
    for key, values in units.items():
        if len(values) < rule.min_samples:
            continue
        middle = statistics.median(values)
        kept = [v for v in values if middle / OUTLIER_FACTOR <= v <= middle * OUTLIER_FACTOR]
        if len(kept) < rule.min_samples:
            continue
        if len(kept) > 1:
            low, _, high = statistics.quantiles(kept, n=4, method="inclusive")
        else:
            low = high = kept[0]
        result[key] = Reference(
            neighborhood=names[key],
            price_per_m2=round(statistics.median(kept), 2),
            samples=len(kept),
            low=round(low, 2),
            high=round(high, 2),
        )
    return result
