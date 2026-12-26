from __future__ import annotations

import math
import os
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from househunter.xlsx import XlsxError, read_xlsx, write_xlsx

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"


def _make_zip(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


def _package(sheets: dict[str, str], rels_target: dict[str, str] | None = None) -> dict:
    """Minimal package by hand: sheets maps a sheet name to its worksheet XML."""
    workbook_sheets = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>'
        for i, name in enumerate(sheets, start=1)
    )
    rels = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
        f'officeDocument/2006/relationships/worksheet" '
        f'Target="{(rels_target or {}).get(name, f"worksheets/sheet{i}.xml")}"/>'
        for i, name in enumerate(sheets, start=1)
    )
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{CONTENT_TYPES}"/>',
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        ),
        "xl/workbook.xml": (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{workbook_sheets}</sheets></workbook>"
        ),
        "xl/_rels/workbook.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rels}</Relationships>"
        ),
    }
    for i, name in enumerate(sheets, start=1):
        parts[f"xl/worksheets/sheet{i}.xml"] = sheets[name]
    return parts


def _sheet(body: str) -> str:
    return (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{body}</sheetData></worksheet>"
    )


def test_round_trip_keeps_values(tmp_path: Path) -> None:
    header = [f"c{i}" for i in range(27)] + ["AB"]  # index 27 is column AB
    first = [None] * 28
    first[0] = "Ação & São Paulo"
    first[1] = "linha 1\nlinha 2"
    first[2] = 1500
    first[3] = True
    first[5] = 1.5
    first[6] = '<tag> "q"'
    first[27] = "X"
    second = ["  espaços  ", "a\tb", -2, False, None, 0.1]
    third = [None, None, 0, None, None, -2.5]
    rows = [header, first, second, third]
    path = tmp_path / "rt.xlsx"

    write_xlsx(path, {"Imóveis": rows})
    got = read_xlsx(path)

    assert got == [
        header,
        first,
        second,
        third,
    ]
    assert got[1][27] == "X"
    assert got[1][1] == "linha 1\nlinha 2"
    assert got[1][6] == '<tag> "q"'
    assert got[2][0] == "  espaços  "
    assert got[1][3] is True and got[2][3] is False
    assert isinstance(got[1][2], int) and got[1][2] == 1500
    assert isinstance(got[1][5], float) and got[1][5] == 1.5
    assert got[2][5] == 0.1


def test_round_trip_float_and_int_types(tmp_path: Path) -> None:
    path = tmp_path / "types.xlsx"
    write_xlsx(path, {"T": [["a", "b", "c"], [2.0, 2, 1e-07]]})
    got = read_xlsx(path)
    assert isinstance(got[1][0], float) and got[1][0] == 2.0
    assert isinstance(got[1][1], int) and got[1][1] == 2
    assert got[1][2] == 1e-07


def test_hyperlinks_in_sheet_and_rels(tmp_path: Path) -> None:
    url = "https://example.org/a?x=1&y=2"
    rows = [["Título", "Link"], ["Casa", url], ["Sem link", "texto comum"]]
    path = tmp_path / "links.xlsx"

    write_xlsx(path, {"Links": rows}, link_columns={"Links": {1}})

    with zipfile.ZipFile(path) as archive:
        sheet_xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        rels_xml = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode("utf-8")
    assert "<hyperlinks>" in sheet_xml
    assert '<hyperlink ref="B2" r:id="rId1"/>' in sheet_xml
    assert "texto comum" in sheet_xml
    assert 'TargetMode="External"' in rels_xml
    rel = ET.fromstring(rels_xml)[0]
    assert rel.get("Target") == url
    assert rel.get("Type").endswith("/hyperlink")
    assert read_xlsx(path) == rows


def test_no_hyperlinks_without_link_columns(tmp_path: Path) -> None:
    path = tmp_path / "nolinks.xlsx"
    write_xlsx(path, {"A": [["h"], ["https://example.org"]]})
    with zipfile.ZipFile(path) as archive:
        assert "xl/worksheets/_rels/sheet1.xml.rels" not in archive.namelist()
        assert "<hyperlinks>" not in archive.read("xl/worksheets/sheet1.xml").decode()


def test_header_bold_style_referenced(tmp_path: Path) -> None:
    path = tmp_path / "style.xlsx"
    write_xlsx(path, {"A": [["Cabeçalho", "x"], ["dado", "y"]]})
    with zipfile.ZipFile(path) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        styles = ET.fromstring(archive.read("xl/styles.xml"))
    header_cell = sheet.find(f"{NS}sheetData/{NS}row/{NS}c")
    assert header_cell.get("r") == "A1"
    style_index = int(header_cell.get("s"))
    xf = styles.find(f"{NS}cellXfs")[style_index]
    font = styles.find(f"{NS}fonts")[int(xf.get("fontId"))]
    assert font.find(f"{NS}b") is not None
    data_cell = sheet.find(f"{NS}sheetData/{NS}row[2]/{NS}c")
    assert data_cell.get("s") is None


def test_freeze_header_and_autofilter(tmp_path: Path) -> None:
    path = tmp_path / "view.xlsx"
    write_xlsx(path, {"Dados": [["a", "b"], ["1", "2"], ["3", "4"]]})
    with zipfile.ZipFile(path) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    pane = sheet.find(f"{NS}sheetViews/{NS}sheetView/{NS}pane")
    assert pane.get("state") == "frozen" and pane.get("ySplit") == "1"
    assert sheet.find(f"{NS}autoFilter").get("ref") == "A1:B3"


def test_two_sheets_read_by_name(tmp_path: Path) -> None:
    path = tmp_path / "two.xlsx"
    write_xlsx(
        path,
        {"Imóveis": [["id", "nome"], [1, "Apto"]], "Links (URLs)": [["url"], ["https://x.test"]]},
    )
    assert read_xlsx(path) == [["id", "nome"], [1, "Apto"]]
    assert read_xlsx(path, sheet="Links (URLs)") == [["url"], ["https://x.test"]]
    assert read_xlsx(path, sheet="Imóveis") == [["id", "nome"], [1, "Apto"]]


def test_read_unknown_sheet_raises(tmp_path: Path) -> None:
    path = tmp_path / "one.xlsx"
    write_xlsx(path, {"Só": [["a"]]})
    with pytest.raises(XlsxError):
        read_xlsx(path, sheet="Outra")


@pytest.mark.parametrize(
    "name",
    ["", "a" * 32, "a[b", "a]b", "a:b", "a*b", "a?b", "a/b", "a\\b", "abc"],
)
def test_bad_sheet_names(tmp_path: Path, name: str) -> None:
    sheets = {"Abc": [["x"]], name: [["y"]]} if name == "abc" else {name: [["y"]]}
    with pytest.raises(XlsxError):
        write_xlsx(tmp_path / "bad.xlsx", sheets)
    assert not (tmp_path / "bad.xlsx").exists()


def test_sheet_name_31_chars_is_fine(tmp_path: Path) -> None:
    name = "n" * 31
    write_xlsx(tmp_path / "ok.xlsx", {name: [["x"]]})
    assert read_xlsx(tmp_path / "ok.xlsx", sheet=name) == [["x"]]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_float_raises(tmp_path: Path, value: float) -> None:
    with pytest.raises(XlsxError):
        write_xlsx(tmp_path / "f.xlsx", {"A": [["h"], [value]]})


def test_unsupported_type_raises(tmp_path: Path) -> None:
    with pytest.raises(XlsxError):
        write_xlsx(tmp_path / "t.xlsx", {"A": [["h"], [{"a": 1}]]})


def test_illegal_control_chars_are_stripped(tmp_path: Path) -> None:
    path = tmp_path / "ctrl.xlsx"
    write_xlsx(path, {"A": [["ab\x00c\x07d\te\nf\rg\x1f\ufffeh"]]})
    assert read_xlsx(path) == [["abcd\te\nf\rgh"]]


def test_atomic_write_leaves_no_tmp(tmp_path: Path) -> None:
    path = tmp_path / "atomic.xlsx"
    write_xlsx(path, {"A": [["h"], ["v"]]})
    assert path.exists()
    assert not Path(str(path) + ".tmp").exists()
    write_xlsx(path, {"A": [["h"], ["v2"]]})
    assert read_xlsx(path) == [["h"], ["v2"]]
    assert sorted(os.listdir(tmp_path)) == ["atomic.xlsx"]


def test_failed_write_keeps_old_file_and_no_tmp(tmp_path: Path) -> None:
    path = tmp_path / "keep.xlsx"
    write_xlsx(path, {"A": [["h"], ["old"]]})
    with pytest.raises(XlsxError):
        write_xlsx(path, {"A": [["h"], [math.nan]]})
    assert read_xlsx(path) == [["h"], ["old"]]
    assert sorted(os.listdir(tmp_path)) == ["keep.xlsx"]


def test_handcrafted_excel_style_file(tmp_path: Path) -> None:
    shared = (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>Nome</t></si>"
        "<si><r><rPr><b/></rPr><t>Ana </t></r><r><t>Silva</t></r></si>"
        "<si><t>Preço</t></si>"
        '<si><t>Joao</t><rPh sb="0" eb="1"><t>XX</t></rPh></si>'
        "</sst>"
    )
    notas = _sheet(
        '<row r="1">'
        '<c r="A1" t="s"><v>0</v></c>'
        '<c r="C1" t="s"><v>2</v></c>'
        "</row>"
        "<row>"  # no r attribute: follows row 1
        '<c r="A2" t="s"><v>1</v></c>'
        '<c r="C2"><v>3</v></c>'
        '<c r="E2" t="str"><f>A2&amp;"!"</f><v>calc</v></c>'
        "</row>"
        '<row r="3">'
        '<c r="B3" t="e"><v>#N/A</v></c>'
        '<c t="b"><v>1</v></c>'  # no r: column C
        '<c r="D3"><v>2.5</v></c>'
        '<c r="E3" t="inlineStr"><is><t>inline</t></is></c>'
        "</row>"
        '<row r="4"><c r="A4" s="2"/></row>'  # styled empty cell
        '<row r="5"><c r="A5" t="s"><v>3</v></c></row>'
    )
    dados = _sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>x</t></is></c></row>')
    parts = _package(
        {"Notas": notas, "Dados": dados},
        rels_target={"Notas": "/xl/worksheets/sheet7.xml", "Dados": "worksheets/sheet3.xml"},
    )
    parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace(
        "</Relationships>",
        '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
    )
    parts["xl/sharedStrings.xml"] = shared
    parts["xl/worksheets/sheet7.xml"] = notas
    parts["xl/worksheets/sheet3.xml"] = dados
    path = _make_zip(tmp_path / "excel.xlsx", parts)

    expected = [
        ["Nome", None, "Preço"],
        ["Ana Silva", None, 3, None, "calc"],
        [None, "#N/A", True, 2.5, "inline"],
        [],
        ["Joao"],
    ]
    assert read_xlsx(path) == expected
    assert read_xlsx(path, sheet="Dados") == [["x"]]


def test_default_sheet_is_first_in_workbook(tmp_path: Path) -> None:
    parts = _package(
        {
            "Primeira": _sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>p</t></is></c></row>'),
            "Segunda": _sheet('<row r="1"><c r="A1" t="inlineStr"><is><t>s</t></is></c></row>'),
        }
    )
    path = _make_zip(tmp_path / "order.xlsx", parts)
    assert read_xlsx(path) == [["p"]]
    assert read_xlsx(path, sheet="Segunda") == [["s"]]


def test_invalid_boolean_and_number_raise(tmp_path: Path) -> None:
    bad_bool = _sheet('<row r="1"><c r="A1" t="b"><v>7</v></c></row>')
    path = _make_zip(tmp_path / "bool.xlsx", _package({"A": bad_bool}))
    with pytest.raises(XlsxError):
        read_xlsx(path)
    bad_num = _sheet('<row r="1"><c r="A1"><v>abc</v></c></row>')
    path = _make_zip(tmp_path / "num.xlsx", _package({"A": bad_num}))
    with pytest.raises(XlsxError):
        read_xlsx(path)


def test_doctype_is_refused(tmp_path: Path) -> None:
    bomb = (
        '<!DOCTYPE worksheet [<!ENTITY a "x"><!ENTITY b "&a;&a;&a;&a;">]>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>&b;</t></is></c></row>'
        "</sheetData></worksheet>"
    )
    path = _make_zip(tmp_path / "doctype.xlsx", _package({"A": bomb}))
    with pytest.raises(XlsxError, match="DOCTYPE"):
        read_xlsx(path)


def test_not_a_zip_raises(tmp_path: Path) -> None:
    path = tmp_path / "text.xlsx"
    path.write_text("isto não é um zip", encoding="utf-8")
    with pytest.raises(XlsxError):
        read_xlsx(path)


def test_missing_parts_raise(tmp_path: Path) -> None:
    parts = _package({"A": _sheet("")})
    del parts["xl/workbook.xml"]
    path = _make_zip(tmp_path / "missing.xlsx", parts)
    with pytest.raises(XlsxError):
        read_xlsx(path)


def test_row_beyond_excel_limit_raises(tmp_path: Path) -> None:
    body = '<row r="1048577"><c r="A1" t="inlineStr"><is><t>x</t></is></c></row>'
    path = _make_zip(tmp_path / "rows.xlsx", _package({"A": _sheet(body)}))
    with pytest.raises(XlsxError):
        read_xlsx(path)


def test_column_beyond_excel_limit_raises(tmp_path: Path) -> None:
    body = '<row r="1"><c r="XFE1" t="inlineStr"><is><t>x</t></is></c></row>'
    path = _make_zip(tmp_path / "cols.xlsx", _package({"A": _sheet(body)}))
    with pytest.raises(XlsxError):
        read_xlsx(path)


def test_link_columns_for_unknown_sheet_raise(tmp_path: Path) -> None:
    with pytest.raises(XlsxError):
        write_xlsx(tmp_path / "l.xlsx", {"A": [["h"]]}, link_columns={"B": {0}})


def test_a_utf16_part_is_refused(tmp_path):
    import zipfile

    path = tmp_path / "x.xlsx"
    write_xlsx(path, {"A": [["x"]]})
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    xml = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY e "EXPANDED">]>'
    parts["xl/worksheets/sheet1.xml"] = (xml + "<worksheet/>").encode("utf-16")
    with zipfile.ZipFile(path, "w") as z:
        for n, d in parts.items():
            z.writestr(n, d)
    with pytest.raises(XlsxError, match="UTF-8"):
        read_xlsx(path, "A")
