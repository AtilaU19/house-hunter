"""Merge program rows into a spreadsheet table the user also edits.

A table is ``list[list[str | float | int | None]]``: row 0 is the header, the
other rows are data (ragged rows are allowed; missing cells read as None).

Managed columns are written by the program. Every other column belongs to the
user and is never changed, cleared, reordered relative to its row, or lost.
Rows are matched by a managed key column. Rows the user added (no key) are kept
as they are, and rows whose key is no longer produced can be marked as gone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

Cell = str | float | int | None


class TableError(ValueError):
    """The table or the merge request cannot be applied without losing data."""


def _name(value: object) -> str:
    """Comparable form of a header cell or column name."""
    if value is None:
        return ""
    return str(value).strip()


def _key(value: Any) -> str | float | int | None:
    """Normalized key of a row; None means the row has no key."""
    if isinstance(value, str):
        # Exact match: sites may use IDs that differ only in case, and a row
        # must never take another property's data.
        return value.strip() or None
    if value is None or isinstance(value, (int, float)):
        return value
    raise TableError(f"unsupported key value: {value!r}")


def _check_value(value: object, column: str) -> None:
    if value is not None and not isinstance(value, (str, int, float, bool)):
        raise TableError(f"unsupported value for column {column!r}: {value!r}")


def _used_width(row: Sequence[Cell]) -> int:
    """Position after the last non-None cell of a row."""
    for i in range(len(row) - 1, -1, -1):
        if row[i] is not None:
            return i + 1
    return 0


def column_index(header: Sequence[Cell], name: str) -> int | None:
    """Index of the column called ``name`` (compared after stripping spaces)."""
    target = _name(name)
    if not target:
        return None
    for i, cell in enumerate(header):
        if _name(cell) == target:
            return i
    return None


def merge(
    existing: list[list[Cell]],
    managed_columns: list[str],
    key_column: str,
    new_rows: list[dict[str, Cell]],
    *,
    gone_column: str | None = None,
    gone_value: str = "",
) -> list[list[Cell]]:
    """Return ``existing`` updated with ``new_rows``; the input is not modified.

    - Header: existing order kept; missing managed columns appended in the order
      of ``managed_columns``; no column is removed.
    - Existing row with a key in ``new_rows``: the managed cells present in its
      dict are replaced; other cells (user cells and managed cells absent from
      the dict) are kept.
    - Existing row with a key not in ``new_rows``: kept; if ``gone_column`` is
      given, that cell is set to ``gone_value``.
    - Existing rows without a key are kept exactly.
    - New keys are appended after the existing rows, in ``new_rows`` order, with
      user cells None.
    """
    managed = [_name(c) for c in managed_columns]
    if "" in managed:
        raise TableError("managed column names must not be empty")
    dup_managed = sorted(n for n, k in Counter(managed).items() if k > 1)
    if dup_managed:
        raise TableError(f"duplicated managed columns: {', '.join(dup_managed)}")

    key_column = _name(key_column)
    if key_column not in managed:
        raise TableError(f"key column {key_column!r} is not a managed column")
    if gone_column is not None:
        gone_column = _name(gone_column)
        if gone_column not in managed:
            raise TableError(f"gone column {gone_column!r} is not a managed column")
        if gone_column == key_column:
            raise TableError("the gone column cannot be the key column")
        _check_value(gone_value, gone_column)

    header: list[Cell] = list(existing[0]) if existing else []
    body = [list(row) for row in existing[1:]]

    # Empty header names are unnamed columns (user data); only real names must be unique.
    dup_header = sorted(
        n for n, k in Counter(_name(h) for h in header if _name(h)).items() if k > 1
    )
    if dup_header:
        raise TableError(f"duplicated column names in existing header: {', '.join(dup_header)}")

    # Cells beyond the header are kept: the header gets unnamed columns for them.
    width = max([len(header)] + [_used_width(row) for row in body])
    header.extend([""] * (width - len(header)))
    present = {_name(h) for h in header}
    for name in managed:
        if name not in present:
            header.append(name)
    width = len(header)

    col = {}
    for i, cell in enumerate(header):
        n = _name(cell)
        if n and n not in col:
            col[n] = i
    key_idx = col[key_column]

    incoming: dict[str | float | int, dict[str, Cell]] = {}
    for item in new_rows:
        values: dict[str, Cell] = {}
        for raw_name, value in item.items():
            name = _name(raw_name)
            if name not in managed:
                raise TableError(f"new row sets a column that is not managed: {name!r}")
            if name in values:
                raise TableError(f"new row sets column {name!r} twice")
            _check_value(value, name)
            values[name] = value
        key = _key(values.get(key_column))
        if key is None:
            raise TableError(f"new row without a key: {dict(item)!r}")
        if key in incoming:
            raise TableError(f"duplicated key in new rows: {key!r}")
        incoming[key] = values

    seen: set = set()
    for row in body:
        key = _key(row[key_idx]) if key_idx < len(row) else None
        if key is None:
            continue
        if key in seen:
            raise TableError(f"duplicated key in existing table: {key!r}")
        seen.add(key)

    out: list[list[Cell]] = []
    for row in body:
        cells: list[Cell] = row[:width] + [None] * (width - len(row))
        key = _key(cells[key_idx])
        if key is not None and key in incoming:
            for name, value in incoming[key].items():
                if name != key_column:
                    cells[col[name]] = value
        elif key is not None and gone_column is not None:
            cells[col[gone_column]] = gone_value
        out.append(cells)

    for key, values in incoming.items():
        if key in seen:
            continue
        cells = [None] * width
        for name, value in values.items():
            cells[col[name]] = value
        out.append(cells)

    return [header, *out]
