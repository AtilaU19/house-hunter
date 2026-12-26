"""Stage 8: the Apps Script map. The generated Code.gs is run in Node with a
fake spreadsheet (skipped when Node is not installed)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from househunter.config import Place, load_config
from househunter.mapcode import render, run_map
from househunter.sheet import column_names

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def cfg(tmp_path, **output):
    base = load_config(ROOT / "config" / "example.yaml")
    out = replace(base.output, tab="Imóveis (House Hunter)", language="pt-BR", **output)
    return replace(base, output=out, data_dir=tmp_path / "data")


def config_of(code: str) -> dict:
    match = re.search(r"var HH = (\{.*?\n\});", code, re.S)
    return json.loads(match.group(1).replace("<\\/", "</"))


def test_render_fills_the_configuration():
    code, page = render(cfg(Path("/tmp")))
    hh = config_of(code)
    assert hh["tab"] == "Imóveis (House Hunter)"
    assert hh["columns"]["lat"] == "Latitude" and hh["columns"]["score"] == "Nota"
    assert hh["text"]["yes"] == ["Yes", "Sim"] and hh["text"]["tiers"] == ["P1", "P2", "P3"]
    assert "Área (m²)" in hh["managed"] and "Area (m²)" in hh["managed"]
    assert hh["places"][0]["name"] == "City center (example)"
    assert "integrity=" in page and "unpkg.com/leaflet@1.9.4" in page


def test_render_escapes_closing_tags_and_quotes(tmp_path):
    hostile = replace(
        cfg(tmp_path),
        places=(Place('</script><script>alert(1)</script>"', -30.0, -51.0),),
    )
    code, _ = render(hostile)
    assert "</script>" not in code
    assert config_of(code)["places"][0]["name"].startswith("</script>")


def test_cli_map_writes_both_files(tmp_path):
    run_map(cfg(tmp_path), report=lambda _: None)
    assert (tmp_path / "data" / "map" / "Code.gs").exists()
    assert (tmp_path / "data" / "map" / "Page.html").exists()


HARNESS = r"""
const fs = require('fs'); const vm = require('vm');
const code = fs.readFileSync(process.argv[2], 'utf8');
const rowsJson = process.argv[3];
const tab = process.argv[4];
const rows = JSON.parse(rowsJson);
const sheet = { getDataRange: () => ({ getValues: () => rows }) };
const ctx = {
  SpreadsheetApp: {
    getActive: () => ({ getSheetByName: (n) => (n === tab ? sheet : null) }),
    getUi: () => ({
      createMenu: () => ({ addItem: function () { return this; }, addToUi: () => null }),
    }),
  },
  HtmlService: {},
};
vm.createContext(ctx);
vm.runInContext(code, ctx);
ctx.onOpen();
process.stdout.write(ctx.getMapData());
"""


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_code_gs_reads_the_tab_by_column_names(tmp_path):
    config = cfg(tmp_path)
    code, _ = render(config)
    (tmp_path / "Code.gs").write_text(code, encoding="utf-8")
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    names = column_names("pt-BR")
    header = [
        "Status",
        names["id"],
        names["score"],
        names["lat"],
        names["lon"],
        names["passes"],
        names["link"],
        "Notas da visita",
    ]
    rows = [
        header,
        [
            "Visitado",
            "guarida:1",
            80.5,
            -30.03,
            -51.22,
            "Sim",
            "https://guarida.com.br/1",
            "boa luz",
        ],
        ["", "guarida:2", 50, "", "", "Não", "https://guarida.com.br/2", ""],  # no coordinates
        ["minha linha", "", "", "", "", "", "", ""],  # a person's row without ID
    ]
    out = subprocess.run(
        [
            NODE,
            str(tmp_path / "harness.js"),
            str(tmp_path / "Code.gs"),
            json.dumps(rows),
            config.output.tab,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    data = json.loads(out.stdout)
    (item,) = data["items"]
    assert item["id"] == "guarida:1" and item["lat"] == -30.03 and item["score"] == "80.5"
    assert ["Status", "Visitado"] in item["notes"] and ["Notas da visita", "boa luz"] in item[
        "notes"
    ]
    assert item["address"] == ""  # a column the tab does not have
    assert "Sim" in data["text"]["yes"]


def run_code(tmp_path, rows):
    config = cfg(tmp_path)
    code, _ = render(config)
    (tmp_path / "Code.gs").write_text(code, encoding="utf-8")
    (tmp_path / "harness.js").write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        [
            NODE,
            str(tmp_path / "harness.js"),
            str(tmp_path / "Code.gs"),
            json.dumps(rows),
            config.output.tab,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_house_hunter_columns_are_never_shown_as_notes(tmp_path):
    n = column_names("pt-BR")
    rows = [
        [n["id"], n["lat"], n["lon"], n["area"], n["bedrooms"], "Area (m²)", "Minha nota"],
        ["guarida:1", -30.03, -51.22, 55, 2, 55, "boa luz"],
    ]
    (item,) = run_code(tmp_path, rows)["items"]
    assert item["notes"] == [["Minha nota", "boa luz"]]


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_blank_and_text_coordinates(tmp_path):
    n = column_names("pt-BR")
    rows = [
        [n["id"], n["lat"], n["lon"]],
        ["guarida:1", " ", " "],  # blank: not at (0, 0)
        ["guarida:2", "-30,03", "-51,22"],  # typed with a decimal comma
        ["guarida:3", -30.04],  # a short row
    ]
    items = run_code(tmp_path, rows)["items"]
    assert [(i["id"], i["lat"]) for i in items] == [("guarida:2", -30.03)]


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_a_tab_without_coordinate_columns_says_so(tmp_path):
    n = column_names("pt-BR")
    data = run_code(tmp_path, [[n["id"], n["score"]], ["guarida:1", 50]])
    assert data["items"] == [] and "Latitude" in data["warning"]


@pytest.mark.skipif(NODE is None, reason="Node is not installed")
def test_page_script_is_valid_javascript(tmp_path):
    _, page = render(cfg(tmp_path))
    script = page.rsplit("<script>", 1)[1].split("</script>", 1)[0]
    (tmp_path / "page.js").write_text(script, encoding="utf-8")
    subprocess.run([NODE, "--check", str(tmp_path / "page.js")], check=True, timeout=60)
    # Text from the sheet is only ever set as text, never as HTML.
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script
