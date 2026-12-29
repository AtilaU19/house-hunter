"""The browser page's server, without sockets: requests go straight to App.handle."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
import yaml

from househunter import app as app_module
from househunter import cli
from househunter.app import App, Job
from househunter.appdata import results_view
from househunter.config import load_config
from househunter.mapcode import menu_name, render
from househunter.models import Listing
from househunter.rank import run_score
from househunter.sheet import run_sheet
from househunter.state import StateStore

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src" / "househunter" / "templates"
NODE = shutil.which("node")
KEY = "test-key"


class FakeJob:
    """A run that does nothing until told to end."""

    def __init__(self, kind, search, command):
        self.kind, self.search, self.command = kind, search, command
        self.running, self.stopped = True, False

    def stop(self):
        self.stopped, self.running = True, False

    def wait(self, timeout):
        pass

    def view(self):
        return {"kind": self.kind, "status": "running" if self.running else "stopped"}


@pytest.fixture
def folder(tmp_path):
    shutil.copytree(ROOT / "config" / "regions", tmp_path / "config" / "regions")
    data = yaml.safe_load((ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    data["data_dir"] = str(tmp_path / "data")
    data["output"]["xlsx_path"] = str(tmp_path / "out.xlsx")
    path = tmp_path / "config" / "local.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return tmp_path / "config"


@pytest.fixture
def app(folder):
    made = App(folder, key=KEY, language="en", start=FakeJob)
    made.listen_as(8765)
    return made


def call(app, method, path, sent=None, **headers):
    sending = {"Host": "127.0.0.1:8765", "X-House-Hunter": KEY, "Content-Type": "application/json"}
    sending.update({k.replace("_", "-"): v for k, v in headers.items()})
    body = b"" if sent is None else json.dumps(sent).encode()
    reply = app.handle(method, path, sending, body)
    answer = json.loads(reply.body) if reply.kind == "application/json" else reply.body
    return reply.status, answer


def listing(sid, **values):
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
        property_type="apartment",
        lat=-30.03,
        lon=-51.22,
        street="Rua Exemplo",
        number=sid,
    )
    return Listing(**{**base, **values})


def score(folder, *listings):
    cfg = load_config(folder / "local.yaml")
    with StateStore(cfg.data_dir / "state.sqlite") as store:
        run = store.start_run("guarida")
        for x in listings:
            store.record(run, x)
            store.save_location(x.key, x.lat, x.lon, "Azenha" if x.lat is not None else None)
            if x.lat is not None:
                store.save_flood(x.key, {"observed_2024": 900.0, "simulation_5_3m": None})
        store.finish_run(run, complete=True)
        run_score(cfg, store=store, report=lambda _: None)
        run_sheet(cfg, store=store, report=lambda _: None)
    return cfg


# --- who may ask -----------------------------------------------------------------------


@pytest.mark.parametrize("host", ["evil.example:8765", "127.0.0.1", "127.0.0.1:80", ""])
def test_another_host_is_refused_even_for_the_page(app, host):
    for path in ("/", "/app.js", "/api/state"):
        assert call(app, "GET", path, Host=host)[0] == 403


@pytest.mark.parametrize("key", ["", "wrong", "é"])
def test_data_needs_the_key(app, key):
    for method, path in (("GET", "/api/state"), ("GET", "/api/searches/local/results"),
                         ("POST", "/api/job"), ("POST", "/api/searches/local")):  # fmt: skip
        status, answer = call(app, method, path, {}, X_House_Hunter=key)
        assert status == 403 and answer == {"problems": [{"key": "err_key"}]}
    assert app.job is None


def test_a_form_posted_by_another_site_is_refused(app):
    kind = "application/x-www-form-urlencoded"
    assert call(app, "POST", "/api/job", {"kind": "update"}, Content_Type=kind)[0] == 415
    assert app.job is None


def test_the_page_and_its_files_state_a_strict_policy(app):
    for path in ("/", "/app.js", "/app.css", "/leaflet.js", "/leaflet.css"):
        reply = app.handle("GET", path, {"Host": "localhost:8765"}, b"")
        assert reply.status == 200 and reply.body
        policy = reply.headers["Content-Security-Policy"]
        assert "default-src 'none'" in policy and "unsafe" not in policy
        assert KEY.encode() not in reply.body
    page = (TEMPLATES / "app.html").read_text(encoding="utf-8")
    assert "style=" not in page and "<script>" not in page  # the policy would refuse them


@pytest.mark.parametrize(
    "path", ["/../pyproject.toml", "/api", "/api/searches/..%2Flocal", "/api/searches/example",
             "/api/searches/local/flood/nowhere", "/api/regions/..", "/app.py"],
)  # fmt: skip
def test_only_known_names_are_found(app, path):
    assert call(app, "GET", path)[0] == 404


# --- searches ----------------------------------------------------------------------------


def test_state_lists_the_searches_and_the_broken_ones_with_their_problems(app, folder):
    (folder / "local-bad.yaml").write_text("search: {mode: swap}\n", encoding="utf-8")
    _, answer = call(app, "GET", "/api/state")
    assert [(s["id"], s.get("mode")) for s in answer["searches"]] == [
        ("local-bad", None),
        ("local", "rent"),
    ]
    assert answer["searches"][0]["problems"] and answer["language"] == "en"
    assert answer["regions"] == [{"id": "porto_alegre", "name": "Porto Alegre, RS"}]
    assert call(app, "GET", "/api/searches/local-bad")[0] == 422


def test_a_search_is_opened_changed_and_saved(app, folder):
    _, opened = call(app, "GET", "/api/searches/local")
    form = {**opened["form"], "max_monthly_total": 3210}
    sent = {"form": form, "version": opened["version"]}
    status, answer = call(app, "POST", "/api/searches/local", sent)
    assert status == 200 and Path(answer["backup"]).exists()
    assert load_config(folder / "local.yaml").filters.max_monthly_total == 3210
    assert call(app, "POST", "/api/searches/local", sent)[0] == 409  # opened before the change


def test_a_wrong_answer_is_told_by_field_and_changes_nothing(app, folder):
    before = (folder / "local.yaml").read_bytes()
    _, opened = call(app, "GET", "/api/searches/local")
    opened["form"]["max_monthly_total"] = None
    status, answer = call(app, "POST", "/api/searches/local", opened)
    assert status == 422
    assert answer["problems"] == [{"field": "max_monthly_total", "key": "err_required"}]
    assert (folder / "local.yaml").read_bytes() == before


def test_an_absurd_number_is_a_wrong_answer(app, folder):
    _, opened = call(app, "GET", "/api/searches/local")
    opened["form"]["max_monthly_total"] = 10**400
    status, answer = call(app, "POST", "/api/searches/local", opened)
    assert status == 422
    assert answer["problems"] == [{"field": "max_monthly_total", "key": "err_number"}]


def test_a_bug_is_answered_not_left_hanging(app, monkeypatch, capsys):
    monkeypatch.setattr(app, "_state", lambda: 1 // 0)
    status, answer = call(app, "GET", "/api/state")
    assert status == 500 and "ZeroDivisionError" in answer["problems"][0]["text"]
    assert "Traceback" in capsys.readouterr().err


def test_a_new_search_is_created_from_the_page(app, folder):
    _, answer = call(app, "GET", "/api/form/buy/porto_alegre")
    form = {**answer["form"], "max_price": 250000, "name": "Casa nova"}
    assert call(app, "POST", "/api/searches", {"form": form}) == (200, {"id": "local-casa-nova"})
    assert load_config(folder / "local-casa-nova.yaml").filters.max_price == 250000


def test_a_region_says_what_a_search_can_choose(app):
    _, region = call(app, "GET", "/api/regions/porto_alegre")
    assert "foxter" in region["sites"]["buy"] and "foxter" not in region["sites"]["rent"]
    assert region["neighborhoods"] is None  # not downloaded: nothing is asked by itself
    assert {m["id"] for m in region["flood_maps"] if m["usual"]} == {
        "observed_2024",
        "simulation_5_3m",
    }


# --- results ------------------------------------------------------------------------------


def test_a_search_that_never_ran_has_empty_results_and_creates_nothing(app, tmp_path):
    status, answer = call(app, "GET", "/api/searches/local/results")
    assert status == 200 and answer["computed_at"] is None and answer["properties"] == []
    assert not (tmp_path / "data").exists()
    assert call(app, "GET", "/api/searches/local/sheet")[0] == 404


def test_results_state_what_is_unknown_and_split_what_fails(app, folder):
    score(folder, listing("1"), listing("2", lat=None, lon=None), listing("3", rent=90000))
    _, passing = call(app, "GET", "/api/searches/local/results")
    _, failing = call(app, "GET", "/api/searches/local/results?failing=1")
    assert (passing["total"], passing["passing"]) == (3, len(passing["properties"]))
    shown = {p["id"]: p for p in passing["properties"] + failing["properties"]}
    assert len(shown) == 3 and "guarida:3" in {p["id"] for p in failing["properties"]}
    one, two = shown["guarida:1"], shown["guarida:2"]
    assert one["neighborhood"] == "Azenha" and one["total"] == 1850 and one["parking"] is None
    # Measured and farther than the limit is not the same as not measured.
    assert one["flood"] == {"observed_2024": 900.0, "simulation_5_3m": None}
    assert two["flood"] == {} and two["lat"] is None and two["neighborhood"] is None
    assert shown["guarida:3"]["failures"] == ["monthly total above budget"]
    assert passing["runs"][0]["site"] == "guarida" and passing["runs"][0]["seen"] == 3
    status, sheet = call(app, "GET", "/api/searches/local/sheet")
    assert status == 200 and sheet[:2] == b"PK"


def test_the_map_is_downloaded_with_its_code_and_how_to_install_it(app, folder):
    cfg = load_config(folder / "local.yaml")
    status, packed = call(app, "GET", "/api/searches/local/map")
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(packed)) as files:
        assert sorted(files.namelist()) == ["Code.gs", "Page.html", "README.txt"]
        code, page = render(cfg)
        assert files.read("Code.gs").decode() == code
        assert files.read("Page.html").decode() == page
        guide = files.read("README.txt").decode()
    assert f'"{cfg.output.tab}"' in guide and menu_name(cfg) in guide and "{" not in guide
    assert not cfg.data_dir.exists()  # nothing is written by asking


def test_results_older_than_the_criteria_are_marked(app, folder):
    import os

    cfg = score(folder, listing("1"))
    os.utime(cfg.path, (time.time() - 60, time.time() - 60))
    assert not results_view(cfg, "en")["outdated"]
    os.utime(cfg.path, (time.time() + 60, time.time() + 60))
    assert results_view(cfg, "en")["outdated"]


def test_a_flood_map_is_drawn_once(app, folder, tmp_path, monkeypatch):
    calls = []
    cfg = load_config(folder / "local.yaml")
    layers = tmp_path / "data" / "layers"
    layers.mkdir(parents=True)
    assert call(app, "GET", "/api/searches/local/flood/observed_2024")[0] == 404
    (layers / cfg.region.flood_dataset["file"]).write_bytes(b"x")
    monkeypatch.setattr(app_module, "flood_file", lambda c: layers / c.region.flood_dataset["file"])
    monkeypatch.setattr(
        app_module, "flood_shape", lambda *a: calls.append(a) or [[[(-30.0, -51.0)]]]
    )
    for _ in range(2):
        status, shape = call(app, "GET", "/api/searches/local/flood/observed_2024")
        assert status == 200 and shape == [[[[-30.0, -51.0]]]]
    assert len(calls) == 1


# --- runs ----------------------------------------------------------------------------------


def test_runs_use_the_command_line_one_at_a_time(app, folder):
    status, _ = call(app, "POST", "/api/job", {"kind": "update", "search": "local"})
    assert status == 200
    command = app.job.command[app.job.command.index("-c") :]
    assert command == ["-c", str(folder / "local.yaml"), "all", "--skip-sites"]
    again = call(app, "POST", "/api/job", {"kind": "search", "search": "local"})
    assert again == (409, {"problems": [{"key": "err_running"}]})
    # The file a run is reading is not changed under it.
    _, opened = call(app, "GET", "/api/searches/local")
    assert call(app, "POST", "/api/searches/local", opened)[0] == 409
    call(app, "POST", "/api/job/stop", {})
    assert app.job.stopped
    assert call(app, "POST", "/api/job", {"kind": "search", "search": "local"})[0] == 200
    assert app.job.command[-1] == "all"


@pytest.mark.parametrize(
    "sent", [{}, {"kind": "all"}, {"kind": "search"}, {"kind": "search", "search": "../local"},
             {"kind": "region", "place": "Canoas"}, {"kind": "region", "place": "--help, RS"},
             {"kind": "region", "place": ["Canoas, RS"]}],
)  # fmt: skip
def test_a_run_of_anything_else_is_refused(app, sent):
    assert call(app, "POST", "/api/job", sent)[0] in (400, 404, 422)
    assert app.job is None


def test_a_city_is_prepared_by_the_region_command(app):
    assert call(app, "POST", "/api/job", {"kind": "region", "place": "Vale Açu, RS"})[0] == 200
    assert app.job.command[-2:] == ["region", "Vale Açu, RS"]


def script(text):
    return [sys.executable, "-c", text]


def test_a_run_is_followed_by_step_and_requests():
    job = Job("search", "x", script("print('[1/2] collect');print('~ a.example 7');print('hello')"))
    job.wait(20)
    view = job.view()
    assert view["status"] == "done" and view["lines"] == ["hello"]
    assert (view["step"], view["steps"], view["step_name"]) == (1, 2, "collect")
    assert view["requests"] == {"a.example": 7}
    failed = Job("search", "x", script("import sys;sys.exit('no luck')"))
    failed.wait(20)
    assert failed.view()["status"] == "failed" and failed.view()["lines"] == ["no luck"]


LASTS = """
import time
from househunter.lifeline import hold
hold()
print('up', flush=True)
time.sleep(60)
"""


def test_a_run_can_be_stopped():
    job = Job("search", "x", script(LASTS))
    limit = time.time() + 20
    while not job.lines and time.time() < limit:
        time.sleep(0.02)
    asked = time.time()
    job.stop()
    job.wait(20)
    assert job.view()["status"] == "stopped" and job.view()["lines"] == ["up"]
    assert time.time() - asked < 10  # it left by itself, before being killed


def test_a_run_does_not_outlive_the_program(tmp_path):
    left = tmp_path / "left"
    run = f"""
import sys, time
from pathlib import Path
from househunter.lifeline import hold
hold()
print('up', flush=True)
try:
    time.sleep(60)
except KeyboardInterrupt:
    Path({str(left)!r}).write_text('interrupted')
"""
    program = f"""
import sys, time
from househunter.app import Job
job = Job('search', 'x', [sys.executable, '-c', {run!r}])
while not job.lines:
    time.sleep(0.02)
print('up', flush=True)
time.sleep(60)
"""
    source = str(Path(cli.__file__).parents[1])
    with subprocess.Popen(
        script(program), stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": source}
    ) as opened:
        assert opened.stdout.readline().strip() == b"up"
        opened.kill()
    limit = time.time() + 20
    while not (left.exists() and left.read_text()) and time.time() < limit:
        time.sleep(0.05)
    assert left.read_text() == "interrupted"


def test_the_command_needs_the_house_hunter_folder(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(cli, "run_app", lambda folder, **kw: calls.append((folder, kw)))
    assert cli.main(["-c", str(tmp_path / "local.yaml"), "app"]) == 1
    assert "regions not found" in capsys.readouterr().err and not calls
    (tmp_path / "regions").mkdir()
    assert cli.main(["-c", str(tmp_path / "local.yaml"), "app", "--no-browser"]) == 0
    assert calls == [(tmp_path, {"language": "pt-BR", "port": None, "open_browser": False})]


# --- the page --------------------------------------------------------------------------------


def test_every_text_exists_in_both_languages():
    text = json.loads((TEMPLATES / "app_text.json").read_text(encoding="utf-8"))
    assert set(text) == {"en", "pt-BR"} and set(text["en"]) == set(text["pt-BR"])
    fields = {k: [sorted(re.findall(r"\{\w+\}", text[x][k])) for x in text] for k in text["en"]}
    assert [k for k, (a, b) in fields.items() if a != b] == []
    script = (TEMPLATES / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r"\bt\('([a-z_0-9]+)'[,)]", script))
    server = "".join(
        (ROOT / "src" / "househunter" / f).read_text(encoding="utf-8")
        for f in ("app.py", "searchform.py")
    )
    used |= set(re.findall(r'"(err_\w+)"', server))
    used |= {f"map_step_{n}" for n in range(1, 6)} | {"map_guide_file"}
    used |= {f"step_{s}" for s in ("collect", "locate", "flood", "prices", "transit", "read",
                                   "dedup", "score", "sheet")}  # fmt: skip
    assert sorted(used - set(text["en"])) == []


def _light(color):
    parts = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    parts = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def _contrast(a, b):
    high, low = sorted((_light(a), _light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_colors_have_the_contrast_of_wcag_aa():
    style = (TEMPLATES / "app.css").read_text(encoding="utf-8")
    script = (TEMPLATES / "app.js").read_text(encoding="utf-8")
    color = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", style))
    assert not re.search(r"--([a-z-]+): var\(--\1\)", style)
    text = [
        (x, y) for x in ("ink", "muted", "accent", "warn", "bad") for y in ("surface", "ground")
    ]
    text += [("accent-dark", "accent-soft"), ("warn", "warn-soft"), ("bad", "bad-soft")]
    text += [("surface", "accent"), ("surface", "bad")]
    assert [p for p in text if _contrast(color[p[0]], color[p[1]]) < 4.5] == []
    edges = [(x, y) for x in ("edge", "accent") for y in ("surface", "ground", "accent-soft")]
    edges.remove(("edge", "accent-soft"))  # no field stands on it
    assert [p for p in edges if _contrast(color[p[0]], color[p[1]]) < 3] == []
    # The score of a home is white over the color of its tier.
    marks = re.findall(r"#[0-9a-f]{6}", re.search(r"TIER_COLORS = \[(.*?)\]", script)[1])
    marks += re.findall(r"(?:FAIL|NO_TIER)_COLOR = '(#[0-9a-f]{6})'", script)
    assert len(marks) == 7 and [m for m in marks if _contrast(m, "#ffffff") < 4.5] == []
    assert "opacity" not in re.search(r"\.home \.mark small \{(.*?)\}", style)[1]
    # The better the tier, the darker its color: the order shows without telling the hues apart.
    lights = [_light(m) for m in marks[:5]]
    assert lights == sorted(lights)


def test_the_map_of_the_spreadsheet_has_the_colors_of_the_page():
    page, sheet = (
        (TEMPLATES / name).read_text(encoding="utf-8") for name in ("app.js", "map_page.html")
    )
    for name in ("TIER_COLORS", "FAIL_COLOR", "NO_TIER_COLOR"):
        value = rf"(?:const|var) {name} = (.*?);"
        assert re.search(value, page)[1] == re.search(value, sheet)[1]


def test_the_page_never_writes_html_from_data():
    script = (TEMPLATES / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_amounts_are_read_as_people_write_them(tmp_path):
    cases = {
        "400.000": 400000, "400 mil": 400000, "R$ 1.500,50": 1500.5, "1,2 milhão": 1200000,
        "2750": 2750, "2,5": 2.5, "350k": 350000, "": None, "310,000": "NaN", "abc": "NaN",
        "-5": "NaN", "1.5.0": "NaN",
    }  # fmt: skip
    points = {"-30.03, -51.22": [-30.03, -51.22], "-30,03; -51,22": [-30.03, -51.22],
              "-30.03,-51.22": [-30.03, -51.22], "x": None, "-30,03": None}  # fmt: skip
    program = tmp_path / "run.js"
    program.write_text(
        "const node={addEventListener(){},matchMedia:()=>node};globalThis.window=node;"
        "globalThis.document={addEventListener(){},getElementById:()=>node};"
        "globalThis.location={search:''};globalThis.fetch=()=>new Promise(()=>{});\n"
        + (TEMPLATES / "app.js").read_text(encoding="utf-8")
        + f"\nconst out=[{json.dumps(list(cases))}.map(parseNumber),"
        f"{json.dumps(list(points))}.map(parsePoint)];"
        "console.log(JSON.stringify(out,(k,v)=>Number.isNaN(v)?'NaN':v));",
        encoding="utf-8",
    )
    done = subprocess.run([NODE, str(program)], capture_output=True, text=True, check=True)
    assert json.loads(done.stdout) == [list(cases.values()), list(points.values())]
