"""Minimal .xlsx reading and writing. Standard library only.

write_xlsx writes sheets of plain values (str, int, float, bool, None) with a bold
header row, a frozen header, an autoFilter and optional real hyperlinks. read_xlsx
reads the values of one sheet, including files saved by Excel or LibreOffice (shared
strings, rich text, inline strings, formula results and errors). Files containing a
DOCTYPE, too-large parts or sheets beyond the Excel limits are refused.
"""

from __future__ import annotations

import contextlib
import math
import os
import posixpath
import re
import zipfile
import zlib
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

__all__ = ["XlsxError", "read_xlsx", "write_xlsx"]

MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384
MAX_PART_BYTES = 200 * 1024 * 1024
SHEET_NAME_MAX_LENGTH = 31

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_M = f"{{{NS_MAIN}}}"
_R_ID = f"{{{NS_REL}}}id"

_XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_CT_MAIN = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_CT_SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
_CT_STYLES = "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"
_REL_OFFICE_DOC = f"{NS_REL}/officeDocument"
_REL_SHEET = f"{NS_REL}/worksheet"
_REL_STYLES = f"{NS_REL}/styles"
_REL_HYPERLINK = f"{NS_REL}/hyperlink"

_HEADER_STYLE = 1  # index into cellXfs in _STYLES_XML: bold font
_STYLES_XML = (
    _XML_DECL
    + f'<styleSheet xmlns="{NS_MAIN}">'
    + '<fonts count="2">'
    + '<font><sz val="11"/><name val="Calibri"/></font>'
    + '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    + "</fonts>"
    + '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    + '<fill><patternFill patternType="gray125"/></fill></fills>'
    + '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    + '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    + '<cellXfs count="2">'
    + '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    + '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    + "</cellXfs>"
    + '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    + "</styleSheet>"
)

_ILLEGAL_XML_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_INVALID_SHEET_NAME_CHARS = frozenset("[]:*?/\\")
_INT_TEXT = re.compile(r"[+-]?[0-9]+")
_CELL_REF = re.compile(r"([A-Za-z]{1,3})([0-9]+)")
_DOCTYPE = re.compile(rb"<!doctype", re.IGNORECASE)


class XlsxError(ValueError):
    """Invalid input for write_xlsx, or a file that read_xlsx cannot read."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clean(text: str) -> str:
    """Drop characters that XML 1.0 does not allow."""
    return _ILLEGAL_XML_CHARS.sub("", text)


def _xml_text(text: str) -> str:
    """Escape element text; carriage returns are kept by writing them as a reference."""
    return escape(text).replace("\r", "&#13;")


def _xml_attr(text: str) -> str:
    return escape(text, {'"': "&quot;", "\n": "&#10;", "\r": "&#13;", "\t": "&#9;"})


def _col_name(index: int) -> str:
    """0-based column index to letters: 0 -> A, 25 -> Z, 26 -> AA."""
    name = ""
    number = index + 1
    while number:
        number, rest = divmod(number - 1, 26)
        name = chr(ord("A") + rest) + name
    return name


def _col_index(letters: str) -> int:
    """Column letters to 0-based index: A -> 0, AA -> 26."""
    number = 0
    for char in letters.upper():
        number = number * 26 + (ord(char) - ord("A") + 1)
    return number - 1


def _check_sheet_names(names: list[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if not isinstance(name, str) or not 1 <= len(name) <= SHEET_NAME_MAX_LENGTH:
            raise XlsxError(f"invalid sheet name (1 to 31 characters): {name!r}")
        if _ILLEGAL_XML_CHARS.search(name) or any(
            char in _INVALID_SHEET_NAME_CHARS for char in name
        ):
            raise XlsxError(f"sheet name with a forbidden character: {name!r}")
        key = name.casefold()
        if key in seen:
            raise XlsxError(f"repeated sheet name (case-insensitive): {name!r}")
        seen.add(key)


def _cell_xml(ref: str, value: Any, style: int | None) -> str:
    if value is None:
        return ""
    style_attr = f' s="{style}"' if style is not None else ""
    if isinstance(value, bool):
        return f'<c r="{ref}"{style_attr} t="b"><v>{int(value)}</v></c>'
    if isinstance(value, int):
        return f'<c r="{ref}"{style_attr}><v>{value}</v></c>'
    if isinstance(value, float):
        if not math.isfinite(value):
            raise XlsxError(f"non-finite number in cell {ref}: {value!r}")
        return f'<c r="{ref}"{style_attr}><v>{value!r}</v></c>'
    if isinstance(value, str):
        text = _xml_text(_clean(value))
        return (
            f'<c r="{ref}"{style_attr} t="inlineStr">'
            f'<is><t xml:space="preserve">{text}</t></is></c>'
        )
    raise XlsxError(f"unsupported type in cell {ref}: {type(value).__name__}")


def _hyperlink_cells(rows: list, columns: set[int]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if not columns:
        return found
    for row_no, row in enumerate(rows, start=1):
        for col, value in enumerate(row):
            if col in columns and isinstance(value, str):
                text = _clean(value)
                if text.lower().startswith(("http://", "https://")):
                    found.append((f"{_col_name(col)}{row_no}", text))
    return found


def _sheet_xml(rows: list, links: list[tuple[str, str]]) -> tuple[str, str]:
    """Return the sheet XML and the autoFilter range ('' when the sheet has no columns)."""
    height = len(rows)
    width = max((len(row) for row in rows), default=0)
    last = f"{_col_name(width - 1)}{height}" if width else "A1"
    out = [
        _XML_DECL,
        f'<worksheet xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">',
        f'<dimension ref="{last if width else "A1"}"/>',
    ]
    if height:
        out.append(
            '<sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
            "</sheetView></sheetViews>"
        )
    else:
        out.append('<sheetViews><sheetView workbookViewId="0"/></sheetViews>')
    out.append("<sheetData>")
    for row_no, row in enumerate(rows, start=1):
        style = _HEADER_STYLE if row_no == 1 else None
        cells = "".join(
            _cell_xml(f"{_col_name(col)}{row_no}", value, style) for col, value in enumerate(row)
        )
        if cells:
            out.append(f'<row r="{row_no}">{cells}</row>')
    out.append("</sheetData>")
    if width:
        out.append(f'<autoFilter ref="A1:{last}"/>')
    if links:
        out.append("<hyperlinks>")
        for index, (ref, _url) in enumerate(links, start=1):
            out.append(f'<hyperlink ref="{ref}" r:id="rId{index}"/>')
        out.append("</hyperlinks>")
    out.append("</worksheet>")
    return "".join(out), (f"A1:{last}" if width else "")


def _sheet_rels_xml(links: list[tuple[str, str]]) -> str:
    items = "".join(
        f'<Relationship Id="rId{index}" Type="{_REL_HYPERLINK}" '
        f'Target="{_xml_attr(url)}" TargetMode="External"/>'
        for index, (_ref, url) in enumerate(links, start=1)
    )
    return f'{_XML_DECL}<Relationships xmlns="{NS_PKG_REL}">{items}</Relationships>'


def _link_columns(
    link_columns: dict[str, set[int]], sheets: dict[str, list]
) -> dict[str, set[int]]:
    checked: dict[str, set[int]] = {}
    for name, columns in link_columns.items():
        if name not in sheets:
            raise XlsxError(f"link_columns names an unknown sheet: {name!r}")
        cols: set[int] = set()
        for col in columns:
            if isinstance(col, bool) or not isinstance(col, int) or col < 0:
                raise XlsxError(f"invalid column index in {name!r}: {col!r}")
            cols.add(col)
        checked[name] = cols
    return checked


def _sheet_quoted(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _workbook_xml(names: list[str], filters: list[str]) -> str:
    sheets = "".join(
        f'<sheet name="{_xml_attr(name)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, name in enumerate(names, start=1)
    )
    defined = "".join(
        f'<definedName name="_xlnm._FilterDatabase" localSheetId="{index}" hidden="1">'
        f"{_xml_text(ref)}</definedName>"
        for index, ref in enumerate(filters)
        if ref
    )
    defined_xml = f"<definedNames>{defined}</definedNames>" if defined else ""
    return (
        _XML_DECL
        + f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
        + f"<sheets>{sheets}</sheets>{defined_xml}</workbook>"
    )


def _workbook_rels_xml(count: int) -> str:
    items = "".join(
        f'<Relationship Id="rId{index}" Type="{_REL_SHEET}" Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, count + 1)
    )
    items += f'<Relationship Id="rId{count + 1}" Type="{_REL_STYLES}" Target="styles.xml"/>'
    return f'{_XML_DECL}<Relationships xmlns="{NS_PKG_REL}">{items}</Relationships>'


def _content_types_xml(count: int) -> str:
    overrides = [
        f'<Override PartName="/xl/workbook.xml" ContentType="{_CT_MAIN}"/>',
        f'<Override PartName="/xl/styles.xml" ContentType="{_CT_STYLES}"/>',
    ]
    overrides += [
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" ContentType="{_CT_SHEET}"/>'
        for index in range(1, count + 1)
    ]
    return (
        _XML_DECL
        + f'<Types xmlns="{NS_CONTENT_TYPES}">'
        + '<Default Extension="rels" '
        + 'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(overrides)
        + "</Types>"
    )


_ROOT_RELS_XML = (
    _XML_DECL
    + f'<Relationships xmlns="{NS_PKG_REL}">'
    + f'<Relationship Id="rId1" Type="{_REL_OFFICE_DOC}" Target="xl/workbook.xml"/>'
    + "</Relationships>"
)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def write_xlsx(
    path: str | os.PathLike[str],
    sheets: dict[str, list[list]],
    *,
    link_columns: dict[str, set[int]] | None = None,
) -> None:
    """Write sheets of values to an .xlsx file, replacing it atomically.

    sheets maps each sheet name to its rows; row 0 is the header. link_columns maps
    a sheet name to the 0-based columns whose http(s) strings become hyperlinks.
    Raises XlsxError for bad names, unsupported values or non-finite floats; nothing
    is written in that case.
    """
    if not isinstance(sheets, dict) or not sheets:
        raise XlsxError("at least one sheet is needed")
    names = list(sheets)
    _check_sheet_names(names)
    for name, rows in sheets.items():
        if not isinstance(rows, list) or not all(isinstance(row, (list, tuple)) for row in rows):
            raise XlsxError(f"sheet {name!r}: rows must be lists")
    columns = _link_columns(link_columns or {}, sheets)

    parts: dict[str, str] = {
        "[Content_Types].xml": _content_types_xml(len(names)),
        "_rels/.rels": _ROOT_RELS_XML,
        "xl/_rels/workbook.xml.rels": _workbook_rels_xml(len(names)),
        "xl/styles.xml": _STYLES_XML,
    }
    filters: list[str] = []
    for index, name in enumerate(names, start=1):
        links = _hyperlink_cells(sheets[name], columns.get(name, set()))
        sheet_xml, filter_range = _sheet_xml(sheets[name], links)
        parts[f"xl/worksheets/sheet{index}.xml"] = sheet_xml
        if links:
            parts[f"xl/worksheets/_rels/sheet{index}.xml.rels"] = _sheet_rels_xml(links)
        filters.append(f"{_sheet_quoted(name)}!{_absolute(filter_range)}" if filter_range else "")
    parts["xl/workbook.xml"] = _workbook_xml(names, filters)

    target = os.fspath(path)
    tmp = target + ".tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
            for part_name, data in parts.items():
                archive.writestr(part_name, data.encode("utf-8"))
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        raise


def _absolute(ref: str) -> str:
    """'A1:C3' -> '$A$1:$C$3'."""
    start, end = ref.split(":")
    return "$" + _split_ref_for_abs(start) + ":$" + _split_ref_for_abs(end)


def _split_ref_for_abs(ref: str) -> str:
    match = _CELL_REF.fullmatch(ref)
    if not match:
        raise XlsxError(f"invalid reference: {ref}")
    return f"{match.group(1)}${match.group(2)}"


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _read_part(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = archive.getinfo(name)
        if info.file_size > MAX_PART_BYTES:
            raise XlsxError(f"part too large: {name}")
        with archive.open(info) as handle:
            data = handle.read(MAX_PART_BYTES + 1)
    except KeyError as exc:
        raise XlsxError(f"missing part in the file: {name}") from exc
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error) as exc:
        raise XlsxError(f"unreadable part in the file: {name}") from exc
    if len(data) > MAX_PART_BYTES:
        raise XlsxError(f"part too large: {name}")
    # Only UTF-8 parts are read (what Excel and LibreOffice write): a UTF-16
    # part could hide a DOCTYPE from the check below.
    if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:200]:
        raise XlsxError(f"only UTF-8 XML parts are supported: {name}")
    if _DOCTYPE.search(data):
        raise XlsxError(f"DOCTYPE is not accepted: {name}")
    return data


def _parse_part(archive: zipfile.ZipFile, name: str) -> ET.Element:
    data = _read_part(archive, name)
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise XlsxError(f"invalid XML in {name}") from exc


def _part_path(target: str, base: str = "xl") -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base, target))


def _relationships(archive: zipfile.ZipFile, name: str) -> dict[str, tuple[str, str]]:
    root = _parse_part(archive, name)
    found: dict[str, tuple[str, str]] = {}
    for rel in root.iter(f"{{{NS_PKG_REL}}}Relationship"):
        rel_id = rel.get("Id")
        if rel_id is not None:
            found[rel_id] = (rel.get("Type", ""), rel.get("Target", ""))
    return found


def _rich_text(element: ET.Element) -> str:
    """Text of a shared string or inline string, with rich-text runs; phonetic runs skipped."""
    pieces: list[str] = []
    for child in element:
        if child.tag == f"{_M}t":
            pieces.append(child.text or "")
        elif child.tag == f"{_M}r":
            pieces.extend(run.text or "" for run in child.findall(f"{_M}t"))
    return "".join(pieces)


def _shared_strings(archive: zipfile.ZipFile, rels: dict[str, tuple[str, str]]) -> list[str]:
    target = next((path for kind, path in rels.values() if kind.endswith("/sharedStrings")), None)
    if target is None:
        return []
    root = _parse_part(archive, _part_path(target))
    return [_rich_text(item) for item in root.findall(f"{_M}si")]


def _int_from(text: str | None, what: str) -> int:
    try:
        return int(text or "")
    except ValueError as exc:
        raise XlsxError(f"invalid {what}: {text!r}") from exc


def _cell_value(cell: ET.Element, shared: list[str]) -> Any:
    kind = cell.get("t", "n")
    value_el = cell.find(f"{_M}v")
    text = value_el.text if value_el is not None else None
    if kind == "s":
        if text is None:
            return None
        index = _int_from(text, "índice de string compartilhada")
        if not 0 <= index < len(shared):
            raise XlsxError(f"shared string index out of range: {index}")
        return shared[index]
    if kind == "inlineStr":
        inline = cell.find(f"{_M}is")
        return None if inline is None else _rich_text(inline)
    if kind == "str":
        return text or ""
    if kind == "e":
        return text
    if kind == "b":
        if text is None:
            return None
        if text.strip() not in ("0", "1"):
            raise XlsxError(f"invalid boolean value: {text!r}")
        return text.strip() == "1"
    if text is None:
        return None
    if kind != "n":
        return text
    number = text.strip()
    try:
        if _INT_TEXT.fullmatch(number):
            return int(number)
        result = float(number)
    except ValueError as exc:
        raise XlsxError(f"invalid number: {text!r}") from exc
    if not math.isfinite(result):
        raise XlsxError(f"non-finite number: {text!r}")
    return result


def _sheet_rows(root: ET.Element, shared: list[str]) -> list[list]:
    cells: dict[int, dict[int, Any]] = {}
    data = root.find(f"{_M}sheetData")
    if data is None:
        return []
    previous_row = 0
    for row_el in data.findall(f"{_M}row"):
        row_ref = row_el.get("r")
        row_no = _int_from(row_ref, "número de linha") if row_ref is not None else previous_row + 1
        if not 1 <= row_no <= MAX_ROWS:
            raise XlsxError(f"row beyond the Excel limit: {row_no}")
        previous_row = row_no
        previous_col = 0
        for cell in row_el.findall(f"{_M}c"):
            ref = cell.get("r")
            if ref is not None:
                match = _CELL_REF.fullmatch(ref)
                if not match:
                    raise XlsxError(f"invalid cell reference: {ref!r}")
                col_no = _col_index(match.group(1)) + 1
                cell_row = _int_from(match.group(2), "número de linha")
            else:
                col_no = previous_col + 1
                cell_row = row_no
            if not 1 <= cell_row <= MAX_ROWS:
                raise XlsxError(f"row beyond the Excel limit: {cell_row}")
            if not 1 <= col_no <= MAX_COLUMNS:
                raise XlsxError(f"column beyond the Excel limit: {col_no}")
            previous_col = col_no
            value = _cell_value(cell, shared)
            if value is not None:
                cells.setdefault(cell_row, {})[col_no] = value
    if not cells:
        return []
    rows: list[list] = []
    for row_no in range(1, max(cells) + 1):
        row_cells = cells.get(row_no)
        if not row_cells:
            rows.append([])
            continue
        row: list[Any] = [None] * max(row_cells)
        for col_no, value in row_cells.items():
            row[col_no - 1] = value
        rows.append(row)
    return rows


# Content a values-only rewrite would lose, by the marker that reveals it.
_LOSSY = (
    (re.compile(rb"<(?:\w+:)?f[\s>/]"), "formulas"),
    (re.compile(rb"<(?:\w+:)?mergeCell[\s>/]"), "merged cells"),
    (re.compile(rb"<(?:\w+:)?dataValidation[\s>/]"), "data validation"),
    (re.compile(rb"<(?:\w+:)?conditionalFormatting[\s>/]"), "conditional formatting"),
)


def content_lost_on_rewrite(path: str | os.PathLike[str]) -> list[str]:
    """What a values-only rewrite of this workbook would lose (formulas, merged
    cells, validation, conditional formatting, charts, images, comments)."""
    found: list[str] = []
    try:
        archive = zipfile.ZipFile(os.fspath(path))
    except zipfile.BadZipFile as exc:
        raise XlsxError("the file is not a valid .xlsx (zip)") from exc
    with archive:
        for name in archive.namelist():
            if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                data = _read_part(archive, name)
                for pattern, label in _LOSSY:
                    if label not in found and pattern.search(data):
                        found.append(label)
            elif (
                name.startswith(("xl/drawings/", "xl/charts/")) and "charts and images" not in found
            ):
                found.append("charts and images")
            elif name.startswith("xl/comments") and "comments" not in found:
                found.append("comments")
    return found


def sheet_names(path: str | os.PathLike[str]) -> list[str]:
    """The names of the sheets of a workbook, in order."""
    try:
        archive = zipfile.ZipFile(os.fspath(path))
    except zipfile.BadZipFile as exc:
        raise XlsxError("the file is not a valid .xlsx (zip)") from exc
    with archive:
        workbook = _parse_part(archive, "xl/workbook.xml")
        return [str(item.get("name")) for item in workbook.findall(f"{_M}sheets/{_M}sheet")]


def read_xlsx(path: str | os.PathLike[str], sheet: str | None = None) -> list[list]:
    """Return the values of one sheet (the first one by default).

    Trailing empty rows and cells are dropped; empty rows in the middle stay as [].
    Raises XlsxError for files that are not valid .xlsx packages or for unknown sheets.
    """
    try:
        archive = zipfile.ZipFile(os.fspath(path))
    except zipfile.BadZipFile as exc:
        raise XlsxError("the file is not a valid .xlsx (zip)") from exc
    with archive:
        workbook = _parse_part(archive, "xl/workbook.xml")
        rels = _relationships(archive, "xl/_rels/workbook.xml.rels")
        entries = workbook.findall(f"{_M}sheets/{_M}sheet")
        if not entries:
            raise XlsxError("the workbook has no sheets")
        if sheet is None:
            entry = entries[0]
        else:
            matches = [item for item in entries if item.get("name") == sheet]
            if not matches:
                raise XlsxError(f"sheet not found: {sheet!r}")
            entry = matches[0]
        rel_id = entry.get(_R_ID)
        if rel_id not in rels or not rels[rel_id][0].endswith("/worksheet"):
            raise XlsxError(f"sheet relationship not found: {rel_id!r}")
        shared = _shared_strings(archive, rels)
        sheet_root = _parse_part(archive, _part_path(rels[rel_id][1]))
        return _sheet_rows(sheet_root, shared)
