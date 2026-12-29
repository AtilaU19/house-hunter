"""`house-hunter app`: the whole search in a page of your own browser.

A small web server that answers only this computer (127.0.0.1). It edits the same
search files as the terminal, runs the same steps in a separate process and shows
their results; it holds no data of its own.

Who may use it: every request must name this server as its host (a site that points
its own domain at 127.0.0.1 is refused) and carry the key that was in the address
the command opened, so neither another site in the browser nor another person of the
computer can read the results or change a search.
"""

from __future__ import annotations

import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
import zipfile
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from househunter import __version__
from househunter.appdata import city_name, region_view, results_view
from househunter.config import MODES, Config, ConfigError, Region, load_config, load_region
from househunter.http import PROGRESS_ENV, FetchError, PoliteClient
from househunter.layers import LayerError
from househunter.lifeline import LIFELINE_ENV
from househunter.mapcode import menu_name, render
from househunter.places import ensure, flood_file, neighborhoods_name, read_neighborhoods
from househunter.searchform import (
    Conflict,
    FormError,
    create,
    form_of,
    new_form,
    search_files,
    update,
    version_of,
)
from househunter.shapes import flood_shape
from househunter.sheet import SheetError
from househunter.state import StateError

DEFAULT_PORT = 8765
HOST = "127.0.0.1"
KEY_HEADER = "X-House-Hunter"
OPEN_HEADER = "X-House-Hunter-Open"
MAX_BODY = 1_000_000
LAYERS = Path("data/layers")
LOG_LINES = 400
STOP_AFTER_SECONDS = 15
# Leaflet 1.9.4 as published, unchanged (BSD-2-Clause, leaflet-LICENSE.txt).
STATIC = {
    "/leaflet.js": ("leaflet.js", "text/javascript; charset=utf-8"),
    "/leaflet.css": ("leaflet.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: https://tile.openstreetmap.org; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    # The key is in the page's address: other sites get at most the origin.
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cache-Control": "no-store",
}
_STEP = re.compile(r"^\[(\d+)/(\d+)\] (\w+)$")
_REQUEST = re.compile(r"^~ (\S+) (\d+)$")


@dataclass
class Reply:
    status: int
    body: bytes
    kind: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)


class Refused(Exception):
    """A request answered with an error the page has a text for."""

    def __init__(self, status: int, key: str, **values: Any):
        super().__init__(key)
        self.status = status
        self.problem = {"key": key, **values}


def _json(value: Any, status: int = 200) -> Reply:
    return Reply(status, json.dumps(value, ensure_ascii=False, allow_nan=False).encode())


def template(name: str) -> bytes:
    return (resources.files("househunter") / "templates" / name).read_bytes()


def own_command() -> list[str]:
    """This same program, to run one command in another process."""
    if getattr(sys, "frozen", False):  # installed: there is no Python to call
        name = "house-hunter.exe" if os.name == "nt" else "house-hunter"
        return [str(Path(sys.executable).with_name(name))]
    return [sys.executable, "-m", "househunter"]


# --- the run in progress ---------------------------------------------------------------


class Job:
    """One command of House Hunter in a process of its own, followed line by line."""

    def __init__(self, kind: str, search: str | None, command: list[str]):
        self.kind, self.search = kind, search
        self.started = time.time()
        self.finished: float | None = None
        self.step, self.steps, self.step_name = 0, 0, ""
        self.requests: dict[str, int] = {}
        self.lines: deque[str] = deque(maxlen=LOG_LINES)
        self.code: int | None = None
        self.stopping = False
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,  # its lifeline: see househunter.lifeline
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={
                **os.environ,
                PROGRESS_ENV: "1",
                LIFELINE_ENV: "1",
                "PYTHONUNBUFFERED": "1",
                "PYTHONUTF8": "1",
            },
            # Installed on Windows, a command would open a black window of its own.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._reader = threading.Thread(target=self._follow, daemon=True)
        self._reader.start()

    def _follow(self) -> None:
        assert self._process.stdout is not None
        with self._process.stdout as output:
            for raw in output:
                line = raw.rstrip()
                step, request = _STEP.match(line), _REQUEST.match(line)
                if step:
                    self.step, self.steps = int(step[1]), int(step[2])
                    self.step_name = step[3]
                    # Each step has a client of its own, which counts from one again.
                    self.requests = {}
                elif request:
                    self.requests = {**self.requests, request[1]: int(request[2])}
                elif line and not self.stopping:  # not the traceback of an interruption
                    self.lines.append(line)
        self.code = self._process.wait()
        self._let_go()
        self.finished = time.time()

    @property
    def running(self) -> bool:
        return self.finished is None

    def stop(self) -> None:
        """Interrupt the process as Ctrl+C would. What each step finished stays; a site
        being collected is dropped whole, so nothing is marked offline by mistake."""
        if not self.running:
            return
        self.stopping = True
        self._let_go()

        def insist() -> None:
            try:
                self._process.wait(STOP_AFTER_SECONDS)
            except subprocess.TimeoutExpired:
                self._process.kill()

        threading.Thread(target=insist, daemon=True).start()

    def _let_go(self) -> None:
        assert self._process.stdin is not None
        try:
            self._process.stdin.close()
        except OSError:
            pass  # it ended meanwhile

    def wait(self, timeout: float) -> None:
        self._reader.join(timeout)

    def view(self) -> dict[str, Any]:
        if self.running:
            status = "stopping" if self.stopping else "running"
        elif self.stopping:
            status = "stopped"
        else:
            status = "done" if self.code == 0 else "failed"
        return {
            "kind": self.kind,
            "search": self.search,
            "status": status,
            "step": self.step,
            "steps": self.steps,
            "step_name": self.step_name,
            "requests": self.requests,
            "seconds": round((self.finished or time.time()) - self.started),
            "lines": list(self.lines),
        }


# --- the application -------------------------------------------------------------------


class App:
    """Answers requests; knows nothing of sockets, so tests call ``handle``."""

    def __init__(
        self,
        folder: Path,
        *,
        language: str = "pt-BR",
        key: str | None = None,
        start: Callable[[str, str | None, list[str]], Job] = Job,
    ):
        self.folder = folder
        self.regions = folder / "regions"
        self.language = language
        self.key = key or secrets.token_urlsafe(24)
        self.hosts: set[str] = set()
        self.job: Job | None = None
        # The installed program, opened twice, asks the first one to show its page.
        self.open_mark = ""
        self.on_open: Callable[[], None] | None = None
        self._start = start
        self._lock = threading.Lock()
        self._shapes: dict[tuple[str, str, float], bytes] = {}

    def listen_as(self, port: int) -> None:
        self.hosts = {f"{HOST}:{port}", f"localhost:{port}"}

    def address(self, port: int) -> str:
        return f"http://{HOST}:{port}/?key={self.key}"

    def close(self) -> None:
        if self.job is not None and self.job.running:
            self.job.stop()
            self.job.wait(STOP_AFTER_SECONDS + 5)

    # -- requests ------------------------------------------------------------

    def handle(self, method: str, target: str, headers: Mapping[str, str], body: bytes) -> Reply:
        reply = self._answer(method, target, headers, body)
        reply.headers = {**HEADERS, **reply.headers}
        return reply

    def _answer(self, method: str, target: str, headers: Mapping[str, str], body: bytes) -> Reply:
        try:
            if headers.get("Host", "") not in self.hosts:
                raise Refused(403, "err_host")
            url = urlsplit(target)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if method == "GET" and url.path in STATIC:
                name, kind = STATIC[url.path]
                return Reply(200, template(name), kind)
            if method == "GET" and url.path == "/":
                # The page itself has nothing private: it asks for the data with the key.
                return Reply(200, template("app.html"), "text/html; charset=utf-8")
            if method == "POST" and url.path == "/open" and self.on_open is not None:
                # Without the key, which only this process knows. The header keeps other
                # sites out: a browser does not send it to another origin unasked.
                if not hmac.compare_digest(
                    headers.get(OPEN_HEADER, "").encode(), self.open_mark.encode()
                ):
                    raise Refused(403, "err_key")
                self.on_open()
                return Reply(204, b"")
            if not hmac.compare_digest(headers.get(KEY_HEADER, "").encode(), self.key.encode()):
                raise Refused(403, "err_key")
            parts = [p for p in url.path.split("/") if p]
            if len(parts) < 2 or parts[0] != "api":
                raise Refused(404, "err_not_found")
            if method == "GET":
                return self._get(parts[1:], query)
            if method == "POST":
                return self._post(parts[1:], self._sent(headers, body))
            raise Refused(405, "err_not_found")
        except Refused as exc:
            return _json({"problems": [exc.problem]}, exc.status)
        except FormError as exc:
            return _json({"problems": exc.problems}, 422)
        except Conflict:
            return _json({"problems": [{"key": "err_conflict"}]}, 409)
        except ConfigError as exc:
            problems = [{"key": "raw", "text": p} for p in exc.problems]
            return _json({"problems": problems}, 422)
        except (StateError, LayerError, FetchError, SheetError, sqlite3.Error, OSError) as exc:
            return _json({"problems": [{"key": "raw", "text": str(exc)}]}, 500)
        except Exception as exc:  # noqa: BLE001 - the page must hear about a bug too
            traceback.print_exc()
            text = f"{type(exc).__name__}: {exc}"
            return _json({"problems": [{"key": "raw", "text": text}]}, 500)

    @staticmethod
    def _sent(headers: Mapping[str, str], body: bytes) -> dict[str, Any]:
        if headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            raise Refused(415, "err_request")
        try:
            data = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            raise Refused(400, "err_request") from None
        if not isinstance(data, dict):
            raise Refused(400, "err_request")
        return data

    def _get(self, parts: list[str], query: dict[str, str]) -> Reply:
        match parts:
            case ["state"]:
                return _json(self._state())
            case ["job"]:
                return _json(self._job_view())
            case ["regions", region]:
                return _json(self._region_view(self._region(region)))
            case ["form", mode, region] if mode in MODES:
                return _json({"form": new_form(mode, self._region(region), self.language)})
            case ["searches", search]:
                path = self._file(search)
                # The version first: a change in between is then seen as a conflict.
                version = version_of(path)
                return _json({"form": form_of(self._load(path)), "version": version})
            case ["searches", search, "results"]:
                cfg = self._load(self._file(search))
                failing = query.get("failing") == "1"
                return _json(results_view(cfg, self.language, failing=failing))
            case ["searches", search, "flood", layer]:
                return self._shape(self._load(self._file(search)), layer)
            case ["searches", search, "sheet"]:
                return self._sheet(self._load(self._file(search)))
            case ["searches", search, "map"]:
                return self._map(self._load(self._file(search)))
        raise Refused(404, "err_not_found")

    def _post(self, parts: list[str], sent: dict[str, Any]) -> Reply:
        match parts:
            case ["searches"]:
                form = self._form(sent)
                with self._lock:
                    path = create(self.folder, form, self._form_region(form), self.language)
                return _json({"id": path.stem})
            case ["searches", search]:
                path, form = self._file(search), self._form(sent)
                with self._lock:
                    if self._busy_with(search):
                        raise Refused(409, "err_running")
                    backup = update(
                        path,
                        form,
                        self._form_region(form),
                        self.language,
                        version=str(sent.get("version")),
                    )
                return _json({"id": search, "backup": str(backup)})
            case ["regions", region, "neighborhoods"]:
                return _json(self._download_neighborhoods(self._region(region)))
            case ["job"]:
                return _json(self._run(sent))
            case ["job", "stop"]:
                if self.job is not None:
                    self.job.stop()
                return _json(self._job_view())
        raise Refused(404, "err_not_found")

    # -- searches and regions --------------------------------------------------

    def _file(self, search: str) -> Path:
        # Only names found in the folder: what the page sends is never a path.
        path = search_files(self.folder).get(search)
        if path is None:
            raise Refused(404, "err_no_search")
        return path

    def _load(self, path: Path) -> Config:
        return load_config(path, self.regions)

    def _region_files(self) -> dict[str, Path]:
        return {p.stem: p for p in sorted(self.regions.glob("*.yaml"))}

    def _region(self, region: Any) -> Region:
        path = self._region_files().get(region) if isinstance(region, str) else None
        if path is None:
            raise Refused(404, "err_no_region")
        problems: list[str] = []
        loaded = load_region(path, problems)
        if loaded is None or problems:
            raise ConfigError(problems)
        return loaded

    def _region_view(self, region: Region) -> dict[str, Any]:
        return region_view(region, LAYERS, self.language)

    @staticmethod
    def _form(sent: dict[str, Any]) -> dict[str, Any]:
        form = sent.get("form")
        if not isinstance(form, dict):
            raise Refused(400, "err_request")
        return form

    def _form_region(self, form: dict[str, Any]) -> Region:
        return self._region(form.get("region"))

    def _state(self) -> dict[str, Any]:
        searches = []
        for search, path in search_files(self.folder).items():
            try:
                cfg = self._load(path)
            except ConfigError as exc:
                searches.append({"id": search, "name": search, "problems": exc.problems})
                continue
            searches.append(
                {
                    "id": search,
                    "name": cfg.name,
                    "mode": cfg.mode,
                    "region": cfg.region.id,
                    "sites": list(cfg.sources),
                    "pause": cfg.http.delay_seconds,
                    "max_requests": cfg.http.max_requests_per_site,
                }
            )
        regions = []
        for region, path in self._region_files().items():
            loaded = load_region(path, problems := [])
            if loaded is not None and not problems:
                regions.append({"id": region, "name": city_name(loaded)})
        return {
            "version": __version__,
            "language": self.language,
            "text": json.loads(template("app_text.json"))[self.language],
            "searches": searches,
            "regions": regions,
            "job": self._job_view(),
        }

    def _download_neighborhoods(self, region: Region) -> dict[str, Any]:
        """The city's official names, for the form: asked by a click, once."""
        if region.neighborhoods:
            LAYERS.mkdir(parents=True, exist_ok=True)
            with self._lock:
                ensure(
                    LAYERS / neighborhoods_name(region.id),
                    str(region.neighborhoods["url"]),
                    PoliteClient(delay_seconds=2, max_requests_per_host=10),
                    lambda _: None,
                    lambda p: read_neighborhoods(p, region.neighborhoods),
                )
        return self._region_view(region)

    # -- files of a result -------------------------------------------------------

    def _shape(self, cfg: Config, layer: str) -> Reply:
        path = flood_file(cfg) if cfg.region.flood_dataset else None
        if layer not in cfg.region.flood_layers or path is None or not path.exists():
            raise Refused(404, "err_not_found")
        at = (str(path), layer, path.stat().st_mtime)
        if at not in self._shapes:
            self._shapes[at] = json.dumps(
                flood_shape(cfg.region, path, layer), separators=(",", ":")
            ).encode()
        return Reply(200, self._shapes[at])

    @staticmethod
    def _sheet(cfg: Config) -> Reply:
        path = Path(cfg.output.xlsx_path)
        if not path.is_file():
            raise Refused(404, "err_no_sheet")
        return Reply(
            200,
            path.read_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def _map(self, cfg: Config) -> Reply:
        """The code of the map inside a Google spreadsheet, with how to install it."""
        code, page = render(cfg)
        text = json.loads(template("app_text.json"))[self.language]
        names = {"tab": cfg.output.tab, "menu": menu_name(cfg)}
        steps = [text[f"map_step_{n}"].format(**names) for n in range(1, 6)]
        guide = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1)) + "\n"
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as files:
            files.writestr("Code.gs", code)
            files.writestr("Page.html", page)
            files.writestr(text["map_guide_file"], guide)
        return Reply(200, packed.getvalue(), "application/zip")

    # -- runs ----------------------------------------------------------------------

    def _job_view(self) -> dict[str, Any] | None:
        return None if self.job is None else self.job.view()

    def _busy_with(self, search: str) -> bool:
        return self.job is not None and self.job.running and self.job.search == search

    def _run(self, sent: dict[str, Any]) -> dict[str, Any]:
        """Start a run: one at a time, so a site is never asked by two at once."""
        base = [*own_command(), "-c"]
        kind, search = sent.get("kind"), None
        if kind in ("search", "update"):
            search = sent.get("search")
            path = self._file(search if isinstance(search, str) else "")
            self._load(path)
            command = [*base, str(path), "all", *(["--skip-sites"] if kind == "update" else [])]
        elif kind == "region":
            place = sent.get("place")
            if not isinstance(place, str) or not re.fullmatch(r"[^-,][^,]{0,80},\s*\w\w", place):
                raise Refused(422, "err_place", field="place")
            command = [*base, str(self.folder / "local.yaml"), "region", place]
        else:
            raise Refused(400, "err_request")
        with self._lock:
            if self.job is not None and self.job.running:
                raise Refused(409, "err_running")
            self.job = self._start(kind, search, command)
            return self.job.view()


# --- the server ------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    app: App
    timeout = 60

    def _serve(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            reply = _json({"problems": [{"key": "err_request"}]}, 413)
            self.close_connection = True
        else:
            body = self.rfile.read(length)
            reply = self.app.handle(self.command, self.path, self.headers, body)
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.kind)
        self.send_header("Content-Length", str(len(reply.body)))
        for name, value in reply.headers.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(reply.body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page was closed

    do_GET = do_POST = _serve

    def log_message(self, *args: Any) -> None:
        """Nothing: the address of a request holds the key."""


class _Server(ThreadingHTTPServer):
    # On Windows this option means something else: two programs at the same port.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def _server(app: App, port: int | None) -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"app": app})
    try:
        server = _Server((HOST, DEFAULT_PORT if port is None else port), handler)
    except OSError:
        if port is not None:
            raise
        server = _Server((HOST, 0), handler)  # any free one
    app.listen_as(server.server_address[1])
    return server


def run_app(
    folder: Path,
    *,
    language: str = "pt-BR",
    port: int | None = None,
    open_browser: bool = True,
    report: Callable[[str], None] = print,
) -> None:
    """Serve the page until Ctrl+C. A run in progress is then stopped."""
    app = App(folder, language=language)
    server = _server(app, port)
    address = app.address(server.server_address[1])
    pt = language == "pt-BR"
    report(f"{'House Hunter aberto em' if pt else 'House Hunter is open at'} {address}")
    report("Ctrl+C para fechar." if pt else "Ctrl+C to close it.")
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(address,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()
