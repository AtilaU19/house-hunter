"""Stage 7: the sheet step. Invented listings; no network (a fake Sheets session)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from househunter.config import FloodMap, load_config
from househunter.dedup_step import run_dedup
from househunter.models import Listing
from househunter.rank import run_score
from househunter.sheet import SheetError, google_session, run_sheet, write_google_sheet
from househunter.state import StateStore
from househunter.table import TableError
from househunter.xlsx import read_xlsx, sheet_names, write_xlsx

ROOT = Path(__file__).resolve().parents[1]
TAB = "Imóveis (House Hunter)"


def cfg(tmp_path, **output):
    base = load_config(ROOT / "config" / "example.yaml")
    out = replace(base.output, xlsx_path=str(tmp_path / "out.xlsx"), tab=TAB, language="pt-BR")
    return replace(base, output=replace(out, **output), data_dir=tmp_path / "data")


def listing(sid, **kw):
    base = dict(
        source="guarida",
        source_id=sid,
        url=f"https://guarida.com.br/imovel/{sid}",
        rent=1500,
        condo_fee=300,
        property_tax=50,
        other_fees=0.0,
        area_m2=60,
        bedrooms=2,
        bathrooms=1,
        parking_spaces=None,
        property_type="apartment",
        lat=-30.03,
        lon=-51.22,
        street="Rua Exemplo",
        number=str(100 + int(sid)),
    )
    base.update(kw)
    return Listing(**base)


def scored_state(store, *listings, complete=False):
    for source in sorted({x.source for x in listings}):
        run = store.start_run(source)
        for x in listings:
            if x.source != source:
                continue
            store.record(run, x)
            store.save_location(x.key, x.lat, x.lon, "Cidade Baixa")
            store.save_flood(x.key, {"observed_2024": 1000.0, "simulation_5_3m": 1000.0})
        store.finish_run(run, complete=complete)


def by_id(table, column):
    header = table[0]
    i_id, i_col = header.index("ID"), header.index(column)
    return {row[i_id]: row[i_col] if i_col < len(row) else None for row in table[1:]}


def test_first_sheet_has_managed_columns_and_values(tmp_path):
    config = cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"), listing("2", rent=1800))
        run_score(config, store=store, report=lambda _: None)
        outcome = run_sheet(config, store=store, report=lambda _: None)
    table = read_xlsx(tmp_path / "out.xlsx", TAB)
    assert outcome.rows == 2 and not outcome.google
    assert table[0][:4] == ["ID", "Posição", "Nota", "Passa nos filtros"]
    assert by_id(table, "Vagas") == {"guarida:1": "N/I", "guarida:2": "N/I"}  # unknown
    assert by_id(table, "Passa nos filtros") == {"guarida:1": "Sim", "guarida:2": "Sim"}
    assert by_id(table, "Situação do anúncio")["guarida:1"] == "ativo"


def test_the_sheet_shows_only_the_chosen_flood_maps(tmp_path):
    config = replace(cfg(tmp_path), flood_maps={"simulation_5_3m": FloodMap(150)})
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    table = read_xlsx(tmp_path / "out.xlsx", TAB)
    assert by_id(table, "Distância da enchente (m)") == {"guarida:1": "simulation_5_3m: 1000"}


def test_user_columns_and_tabs_survive_every_run(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"), listing("2", rent=1800))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
        # A person adds two columns between the managed ones, sorts the rows,
        # and adds a tab of their own.
        table = read_xlsx(path, TAB)
        header = table[0][:3] + ["Status", "Notas da visita"] + table[0][3:]
        rows = [r[:3] + ([None, None] + r[3:]) for r in table[1:]]
        for r in rows:
            if r[0] == "guarida:1":
                r[3], r[4] = "Visitado", "Gostei da sala; vizinho barulhento"
        write_xlsx(path, {TAB: [header] + rows[::-1], "Minhas contas": [["Item", 10]]})
        # The listing gets cheaper and a new one appears.
        scored_state(store, listing("1", rent=1400), listing("3", rent=1600))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    after = read_xlsx(path, TAB)
    assert by_id(after, "Notas da visita")["guarida:1"] == "Gostei da sala; vizinho barulhento"
    assert by_id(after, "Status")["guarida:1"] == "Visitado"
    assert by_id(after, "Aluguel / preço")["guarida:1"] == 1400
    assert set(by_id(after, "ID")) == {"guarida:1", "guarida:2", "guarida:3"}
    assert "Minhas contas" in sheet_names(path)
    assert read_xlsx(path, "Minhas contas") == [["Item", 10]]


def test_a_listing_that_goes_offline_keeps_its_row_and_notes(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"), listing("2"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
        table = read_xlsx(path, TAB)
        table[0].append("Notas da visita")
        for r in table[1:]:
            r.extend([None] * (len(table[0]) - 1 - len(r)))
            r.append("Ligar para o corretor" if r[0] == "guarida:2" else None)
        write_xlsx(path, {TAB: table})
        scored_state(store, listing("1"), complete=True)  # guarida:2 goes offline
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    after = read_xlsx(path, TAB)
    assert by_id(after, "Situação do anúncio")["guarida:2"] == "fora do ar"
    assert by_id(after, "Notas da visita")["guarida:2"] == "Ligar para o corretor"


def test_a_property_found_to_be_a_duplicate_points_to_the_row_it_joined(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")
    path = tmp_path / "out.xlsx"
    fake = FakeSheets({})
    quiet = dict(report=lambda _: None)

    def other(sid, **kw):
        return listing(sid, source="leindecker", url=f"https://example.org/{sid}", **kw)

    elsewhere = other("2", street="Rua Inventada", lat=-30.05)
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"), listing("3"), elsewhere)
        run_score(config, store=store, **quiet)
        run_sheet(config, store=store, session=fake, **quiet)
        table = read_xlsx(path, TAB)
        table[0].append("Notas da visita")
        for r in table[1:]:
            r.extend([None] * (len(table[0]) - 1 - len(r)))
            r.append("Boa luz" if r[0] == "leindecker:2" else None)
        write_xlsx(path, {TAB: table})
        # The other site corrects its address, and lists the third one too.
        scored_state(store, other("2", number="101"), other("4", number="103"))
        run_dedup(config, store=store, **quiet)
        run_score(config, store=store, **quiet)
        run_sheet(config, store=store, session=fake, **quiet)
    for after in (read_xlsx(path, TAB), fake.tabs[TAB]):
        assert set(by_id(after, "ID")) == {"guarida:1", "guarida:3", "leindecker:2"}  # no row for 4
        status = by_id(after, "Situação do anúncio")
        assert (status["guarida:1"], status["leindecker:2"]) == ("ativo", "repetido")
        assert by_id(after, "Passa nos filtros")["leindecker:2"] == "Não"
        assert by_id(after, "Posição")["leindecker:2"] == "N/I"
        assert by_id(after, "Reprovado por")["leindecker:2"] == "mesmo imóvel que guarida:1"
        assert by_id(after, "Aluguel / preço")["leindecker:2"] == 1500  # as last seen
    assert by_id(read_xlsx(path, TAB), "Notas da visita")["leindecker:2"] == "Boa luz"


def test_a_foreign_tab_is_never_touched(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    write_xlsx(path, {TAB: [["Endereço", "Notas"], ["Rua Exemplo, 1", "minha planilha"]]})
    before = path.read_bytes()
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        with pytest.raises(TableError, match="not written by House Hunter"):
            run_sheet(config, store=store, report=lambda _: None)
    assert path.read_bytes() == before


class FakeResponse:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}
        self.content = json.dumps(self._data).encode()

    def json(self):
        return self._data


class FakeSheets:
    """Just enough of the Sheets API: one spreadsheet, tabs of values; a null
    value in a batch update leaves the cell as it is, as the real API does."""

    def __init__(self, tabs):
        self.tabs = tabs
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        if "fields=sheets.properties.title" in url:
            return FakeResponse(data={"sheets": [{"properties": {"title": t}} for t in self.tabs]})
        return FakeResponse(data={"values": self.tabs[TAB]})

    def post(self, url, json, **kwargs):
        self.calls.append(("POST", url))
        self.ranges = [d["range"] for d in json.get("data", [])]
        if url.endswith(":batchUpdate") and "requests" in json:
            self.tabs[json["requests"][0]["addSheet"]["properties"]["title"]] = []
            return FakeResponse(data={})
        assert json["valueInputOption"] == "RAW"
        for item in json["data"]:
            col = item["range"].rsplit("!", 1)[1].split("1:")[0]
            index = 0
            for ch in col:
                index = index * 26 + ord(ch) - 64
            index -= 1
            table = self.tabs[TAB]
            for r, (value,) in enumerate(item["values"]):
                if value is None:
                    continue
                while len(table) <= r:
                    table.append([])
                row = table[r]
                row.extend([None] * (index + 1 - len(row)))
                row[index] = value
        return FakeResponse(data={})

    def put(self, url, json, **kwargs):
        raise AssertionError("the whole tab must never be written")


def test_google_sheet_creates_its_tab_and_keeps_user_cells(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        fake = FakeSheets({"Outra aba": [["a"]]})
        outcome = run_sheet(config, store=store, session=fake, report=lambda _: None)
        assert outcome.google
        assert any(u.endswith(":batchUpdate") for m, u in fake.calls if m == "POST")
        # A person writes notes in the sheet; the next run keeps them.
        fake.tabs[TAB][0].append("Notas da visita")
        fake.tabs[TAB][1].append("Boa luz")
        from househunter.sheet import build_rows

        write_google_sheet(config, build_rows(config, store), fake)
    assert fake.tabs[TAB][1][-1] == "Boa luz"
    assert fake.tabs["Outra aba"] == [["a"]]


def test_google_sheet_refuses_a_foreign_tab_without_writing(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")
    fake = FakeSheets({TAB: [["Endereço"], ["Rua Exemplo, 1"]]})
    with pytest.raises(TableError):
        write_google_sheet(config, [], fake)
    assert not any(method == "PUT" for method, _ in fake.calls)


def test_google_credentials_come_only_from_the_environment(tmp_path, monkeypatch):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")
    monkeypatch.delenv(config.output.credentials_env, raising=False)
    with pytest.raises(SheetError, match="environment variable"):
        google_session(config)


def test_every_previous_xlsx_is_kept_before_rewriting(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
        first = path.read_bytes()
        run_sheet(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    backups = sorted(tmp_path.glob("out.*.xlsx"))
    assert len(backups) == 2 and backups[0].read_bytes() == first


def test_google_writes_only_its_own_cells(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")
    fake = FakeSheets(
        {
            TAB: [
                ["ID", "Minha conta", "Nota", "Notas da visita"],
                ["guarida:1", "=2*3", 50, "007"],
                [None, "linha minha", "não é ID", "12/05"],
            ]
        }
    )
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        from househunter.sheet import build_rows

        rows = build_rows(config, store)
    write_google_sheet(config, rows, fake)
    tab = fake.tabs[TAB]
    assert tab[1][1] == "=2*3" and tab[1][3] == "007"  # a person's cells untouched
    assert tab[2][:4] == [None, "linha minha", "não é ID", "12/05"]  # a row without ID
    assert tab[1][2] != 50  # the managed score was updated
    # Only House Hunter's columns were sent: never B (Minha conta) or D (notes).
    written = {r.rsplit("!", 1)[1].split("1:")[0] for r in fake.ranges}
    assert "B" not in written and "D" not in written and "A" in written and "C" in written
    gets = [url for method, url in fake.calls if method == "GET"]
    assert any("valueRenderOption=FORMULA" in u for u in gets)


def test_an_unreadable_tab_stops_the_step_and_keeps_the_file(tmp_path):
    import zipfile

    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    write_xlsx(path, {TAB: [["ID", "Notas"], ["guarida:1", "Minha linha"]]})
    # Damage the tab's XML the way a broken editor could.
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        b"</sheetData>", b'<row r="50"><c r="A50"><v>abc</v></c></row></sheetData>'
    )
    with zipfile.ZipFile(path, "w") as z:
        for n, d in parts.items():
            z.writestr(n, d)
    before = path.read_bytes()
    from househunter.xlsx import XlsxError

    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        with pytest.raises(XlsxError):
            run_sheet(config, store=store, report=lambda _: None)
    assert path.read_bytes() == before and not list(tmp_path.glob("out.*.xlsx"))


def test_a_workbook_with_formulas_is_refused_not_flattened(tmp_path):
    import zipfile

    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    write_xlsx(path, {TAB: [["ID", "Conta"], ["guarida:1", 6]]})
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        b"<v>6</v>", b"<f>2*3</f><v>6</v>"
    )
    with zipfile.ZipFile(path, "w") as z:
        for n, d in parts.items():
            z.writestr(n, d)
    before = path.read_bytes()
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        with pytest.raises(SheetError, match="formulas"):
            run_sheet(config, store=store, report=lambda _: None)
    assert path.read_bytes() == before


def test_changing_the_language_does_not_duplicate_columns(tmp_path):
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(cfg(tmp_path), store=store, report=lambda _: None)
        run_sheet(cfg(tmp_path), store=store, report=lambda _: None)
        width = len(read_xlsx(path, TAB)[0])
        run_sheet(cfg(tmp_path, language="en"), store=store, report=lambda _: None)
    header = read_xlsx(path, TAB)[0]
    assert len(header) == width and "Listing status" in header


def test_an_id_retyped_in_another_case_loses_nothing(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
        table = read_xlsx(path, TAB)
        table[0].append("Notas da visita")
        table[1][0] = "GUARIDA:1"
        table[1].extend([None] * (len(table[0]) - 1 - len(table[1])) + ["minha nota"])
        write_xlsx(path, {TAB: table})
        run_sheet(config, store=store, report=lambda _: None)
    after = read_xlsx(path, TAB)
    # IDs match exactly: the retyped row keeps its note (nothing is lost) and
    # the property gets a row of its own again.
    notes = by_id(after, "Notas da visita")
    assert notes["GUARIDA:1"] == "minha nota" and "guarida:1" in notes


def test_no_results_never_marks_every_row_offline(tmp_path):
    config = cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    with StateStore(tmp_path / "empty.sqlite") as empty:
        with pytest.raises(SheetError, match="no results"):
            run_sheet(config, store=empty, report=lambda _: None)


def test_google_auth_errors_become_a_message(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")

    class Broken:
        def get(self, url, **kwargs):
            raise RuntimeError("token refresh failed")

    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1"))
        run_score(config, store=store, report=lambda _: None)
        with pytest.raises(SheetError, match="token refresh failed"):
            run_sheet(config, store=store, session=Broken(), report=lambda _: None)


def test_google_error_says_why(tmp_path):
    config = cfg(tmp_path, google_sheet_id="exemplo-id")

    class Denied:
        def get(self, url, **kwargs):
            return FakeResponse(403, {"error": {"message": "The caller does not have permission"}})

    with pytest.raises(SheetError, match="does not have permission"):
        write_google_sheet(config, [], Denied())


def test_ids_differing_only_in_case_stay_apart(tmp_path):
    from househunter.table import merge

    merged = merge(
        [["ID", "Rank"], ["quintoandar:AbC1", 1]],
        ["ID", "Rank"],
        "ID",
        [{"ID": "quintoandar:abc1", "Rank": 9}],
    )
    assert merged[1] == ["quintoandar:AbC1", 1] and merged[2] == ["quintoandar:abc1", 9]


def cli_config(tmp_path):
    import shutil

    import yaml

    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    data["data_dir"] = str(tmp_path / "data")
    data["output"]["xlsx_path"] = str(tmp_path / "out.xlsx")
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "regions")
    path = tmp_path / "search.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def test_cli_sheet_writes_the_file(tmp_path, capsys):
    from househunter.cli import main

    assert main(["-c", str(cli_config(tmp_path)), "sheet"]) == 0
    assert (tmp_path / "out.xlsx").exists()


def test_cli_all_stops_at_the_first_failing_step(tmp_path, monkeypatch, capsys):
    from househunter import cli

    calls = []

    def failing(cfg, **kwargs):
        calls.append("collect")
        raise ValueError("collection failed")

    def later(cfg, **kwargs):
        calls.append("later")

    monkeypatch.setattr(cli, "run_collection", failing)
    for name in ("run_read", "run_dedup", "run_locate", "run_flood", "run_score", "run_sheet"):
        monkeypatch.setattr(cli, name, later)
    assert cli.main(["-c", str(cli_config(tmp_path)), "all"]) == 1
    assert calls == ["collect"] and "collection failed" in capsys.readouterr().err


def test_coordinates_keep_their_precision(tmp_path):
    config = cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1", lat=-30.0434331, lon=-51.1872701))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    table = read_xlsx(tmp_path / "out.xlsx", TAB)
    assert by_id(table, "Latitude")["guarida:1"] == -30.043433
    assert by_id(table, "Longitude")["guarida:1"] == -51.18727


def test_the_sheet_never_shows_a_point_outside_the_region(tmp_path):
    config = cfg(tmp_path)
    with StateStore(tmp_path / "s.sqlite") as store:
        far = listing("1", lat=-13.901082, lon=-50.713422)
        run = store.start_run("guarida")
        store.record(run, far)
        store.finish_run(run, complete=False)
        # Rows an older version wrote for that point.
        store.save_location(far.key, -13.901082, -50.713422, "Cidade Baixa")
        store.save_flood(far.key, {"observed_2024": None, "simulation_5_3m": None})
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    table = read_xlsx(tmp_path / "out.xlsx", TAB)
    assert by_id(table, "Latitude")["guarida:1"] == "N/I"
    assert by_id(table, "Bairro (oficial)")["guarida:1"] == "N/I"
    assert by_id(table, "Distância da enchente (m)")["guarida:1"] == "N/I"


def test_every_score_label_has_a_portuguese_name():
    import re

    from househunter import scoring
    from househunter.sheet import _label

    source = Path(scoring.__file__).read_text(encoding="utf-8")
    labels = set(re.findall(r'n\.(?:confirm|fail)\("([^"{]+)"\)', source))
    labels |= {f"listing text ({t})" for t in ("not read", "empty")}
    assert "elevator or floor" in labels and "condition" in labels
    untranslated = sorted(x for x in labels if _label(x, "pt-BR") == x)
    assert untranslated == []


def test_the_neighborhood_in_the_listing_is_shown_but_not_used(tmp_path):
    base = cfg(tmp_path)
    config = replace(base, excluded_neighborhoods=("Bairro Exemplo",))
    placed = listing("1", neighborhood="Outro Nome")
    unplaced = listing("2", neighborhood="Bairro Exemplo", lat=None, lon=None)
    silent = listing("3", neighborhood=" ", lat=None, lon=None)
    with StateStore(tmp_path / "s.sqlite") as store:
        run = store.start_run("guarida")
        for x in (placed, unplaced, silent):
            store.record(run, x)
        store.save_location(placed.key, placed.lat, placed.lon, "Cidade Baixa")
        store.finish_run(run, complete=False)
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
    table = read_xlsx(tmp_path / "out.xlsx", TAB)
    at = table[0].index("Bairro (oficial)")
    assert table[0][at + 1] == "Bairro (anúncio)"
    assert by_id(table, "Bairro (oficial)") == {
        "guarida:1": "Cidade Baixa",
        "guarida:2": "N/I",
        "guarida:3": "N/I",
    }
    assert by_id(table, "Bairro (anúncio)") == {
        "guarida:1": "Outro Nome",
        "guarida:2": "Bairro Exemplo",
        "guarida:3": "N/I",
    }
    # The unchecked name neither excludes the property nor gives it points.
    assert "bairro excluído" not in by_id(table, "Reprovado por")["guarida:2"]
    assert "bairro" in by_id(table, "A confirmar")["guarida:2"].split("; ")
    assert by_id(table, "Nota")["guarida:2"] == by_id(table, "Nota")["guarida:3"]


def test_an_older_sheet_gets_the_new_column_at_the_end(tmp_path):
    config = cfg(tmp_path)
    path = tmp_path / "out.xlsx"
    with StateStore(tmp_path / "s.sqlite") as store:
        scored_state(store, listing("1", neighborhood="Bairro Exemplo"))
        run_score(config, store=store, report=lambda _: None)
        run_sheet(config, store=store, report=lambda _: None)
        table = read_xlsx(path, TAB)  # as an older version wrote it, with notes
        at = table[0].index("Bairro (anúncio)")
        old = [row[:at] + row[at + 1 :] for row in table]
        old = [old[0] + ["Notas"], old[1] + ["Gostei"]]
        write_xlsx(path, {TAB: old})
        run_sheet(config, store=store, report=lambda _: None)
    after = read_xlsx(path, TAB)
    assert after[0] == old[0] + ["Bairro (anúncio)"]
    assert by_id(after, "Notas") == {"guarida:1": "Gostei"}
    assert by_id(after, "Bairro (anúncio)") == {"guarida:1": "Bairro Exemplo"}
