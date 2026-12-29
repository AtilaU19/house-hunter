"""House Hunter as an installed program: a window of its own, with no terminal and no
browser to open.

The window (window.py) shows the page and closes everything. The page, the runs and the
files are the ones of `house-hunter app`; what changes is where they live: a folder of
the person's own, apart from the program, which an update or an uninstall does not touch.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import ssl
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, TextIO

from househunter import __version__, menu
from househunter.app import HOST, OPEN_HEADER, App, Job, _server, own_command

NAME = "House Hunter"
FOLDER_ENV = "HOUSE_HUNTER_FOLDER"
PORT_FILE = "port"
LOCK_FILE = "lock"
LOG_FILE = "house-hunter.log"
SHIPPED = ".shipped.json"
WAIT_SECONDS = 30  # for a program that is still opening to answer, or closing to end
LOG_BYTES = 1_000_000
MUTEX = "HouseHunterIsOpen"  # the installer asks the person to close the program first
TEXT = {
    "pt-BR": {
        "sure": "Há uma busca em andamento. Parar a busca e fechar?",
        "stop": "Parar e fechar",
        "stay": "Continuar no programa",
        "unsaved": "Você mudou critérios e não salvou. Fechar sem salvar?",
        "discard": "Fechar sem salvar",
        "yes": "Sim",
        "no": "Não",
        "saved": "{name} foi salvo em {folder}",
        "not_saved": "Não foi possível salvar o arquivo",
        "open_file": "Abrir",
        "open_folder": "Mostrar a pasta",
        "dismiss": "Fechar aviso",
        "cut": "Recortar",
        "copy": "Copiar",
        "paste": "Colar",
        "open_link": "Abrir no navegador",
        "copy_link": "Copiar o endereço",
        "menu_question": "Quer abrir o House Hunter pelo menu de aplicativos da próxima vez?",
        "menu": "Pôr no menu de aplicativos",
        "not_now": "Não perguntar mais",
        "in_menu": "Pronto: o House Hunter está no menu.",
        "no_menu": "Não foi possível pôr no menu:",
        "broke": "A página parou de funcionar. Feche o House Hunter e abra de novo.",
        "failed": "O House Hunter não conseguiu abrir.",
        "details": "Detalhes em",
        "silent": "O House Hunter já está aberto, mas não responde. Feche-o e abra de novo.",
    },
    "en": {
        "sure": "A search is running. Stop it and close?",
        "stop": "Stop and close",
        "stay": "Stay in the program",
        "unsaved": "You changed criteria and did not save them. Close without saving?",
        "discard": "Close without saving",
        "yes": "Yes",
        "no": "No",
        "saved": "{name} was saved in {folder}",
        "not_saved": "Could not save the file",
        "open_file": "Open",
        "open_folder": "Show the folder",
        "dismiss": "Close message",
        "cut": "Cut",
        "copy": "Copy",
        "paste": "Paste",
        "open_link": "Open in the browser",
        "copy_link": "Copy the address",
        "menu_question": "Open House Hunter from the applications menu next time?",
        "menu": "Add to the applications menu",
        "not_now": "Do not ask again",
        "in_menu": "Done: House Hunter is in the menu.",
        "no_menu": "Could not add it to the menu:",
        "broke": "The page stopped working. Close House Hunter and open it again.",
        "failed": "House Hunter could not open.",
        "details": "Details in",
        "silent": "House Hunter is already open but does not answer. Close it and open it again.",
    },
}


# --- the person's folder ---------------------------------------------------------------


def person_folder() -> Path:
    """Where the searches and results live. Not the roaming nor the documents folder:
    those are often copied to a server while the database is being written."""
    if chosen := os.environ.get(FOLDER_ENV):
        return Path(chosen)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / NAME
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "house-hunter"


def shipped_regions() -> Path:
    """The region files that come with the program."""
    if packed := getattr(sys, "_MEIPASS", None):
        return Path(packed) / "regions"
    return Path(__file__).parents[2] / "config" / "regions"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def prepare(folder: Path, shipped: Path) -> None:
    """Create the folder and bring the region files up to date. One the person changed,
    or that did not come with the program, is left as it is."""
    regions = folder / "config" / "regions"
    regions.mkdir(parents=True, exist_ok=True)
    record = regions / SHIPPED
    try:
        known = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    if not isinstance(known, dict):
        known = {}
    for source in sorted(shipped.glob("*.yaml")):
        new, target = source.read_bytes(), regions / source.name
        if target.exists():
            current = _digest(target.read_bytes())
            if current != _digest(new) and known.get(source.name) != current:
                continue
        try:
            _replace(target, new)
        except OSError:
            if target.exists():  # open in another program: the next start tries again
                continue
            raise
        known[source.name] = _digest(new)
    _replace(record, json.dumps(known, indent=2, sort_keys=True).encode())


def _replace(target: Path, data: bytes) -> None:
    draft = target.with_name(target.name + ".tmp")
    draft.write_bytes(data)
    os.replace(draft, target)


# --- one program per folder ------------------------------------------------------------


class Turn:
    """Held while the program is open; the system gives it back even after a crash."""

    def __init__(self, folder: Path):
        self._file = (folder / LOCK_FILE).open("ab")

    def take(self) -> bool:
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def close(self) -> None:
        self._file.close()


def mark(folder: Path) -> str:
    """Tells the program of this folder from another one at the same port. No secret."""
    return _digest(str(folder.resolve()).encode())[:32]


def show_open_one(folder: Path) -> bool:
    """Ask the program that is already open to show its page (only it knows the key)."""
    try:
        port = int((folder / PORT_FILE).read_text(encoding="ascii"))
        link = http.client.HTTPConnection(HOST, port, timeout=5)
        try:
            link.request("POST", "/open", headers={OPEN_HEADER: mark(folder)})
            return link.getresponse().status == 204
        finally:
            link.close()
    except (OSError, ValueError, OverflowError, http.client.HTTPException):
        return False  # still opening, or the port of a program that ended


def first_or_shown(folder: Path, wait: float = WAIT_SECONDS) -> Turn | None:
    """The turn of this program, or None when the one already open showed its page.
    Raises TimeoutError when that one neither answers nor ends."""
    until = time.monotonic() + wait
    turn = Turn(folder)
    while not turn.take():
        if show_open_one(folder):
            turn.close()
            return None
        if time.monotonic() >= until:
            turn.close()
            raise TimeoutError
        time.sleep(0.3)
    return turn


class Program:
    """The page being served, without any window: what the window opens and closes."""

    def __init__(self, folder: Path, *, language: str = "pt-BR"):
        # The search files name their data folders relative to the one the program runs in.
        os.chdir(folder)
        self.app = App(Path("config"), language=language)
        self.server: ThreadingHTTPServer = _server(self.app, None)
        port = self.server.server_address[1]
        self.address = self.app.address(port)
        # Called from another thread when the program is opened again.
        self.show: Callable[[], None] = lambda: None
        self.app.open_mark, self.app.on_open = mark(folder), lambda: self.show()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        (folder / PORT_FILE).write_text(str(port), encoding="ascii")

    @property
    def busy(self) -> bool:
        return self.app.job is not None and self.app.job.running

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.close()


# --- the window ------------------------------------------------------------------------


def _packed(name: str) -> Path:
    """A file that comes with the installed program."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parents[2] / "packaging")) / name


def _sandbox_works() -> bool:
    """Whether this Linux lets a program isolate a part of itself, as browsers do with
    the pages. Some only allow it to the programs they know, and the browser would not
    start. Tried in a process of its own, because it cannot be undone."""
    import ctypes

    new_user, new_network = 0x10000000, 0x40000000
    libc = ctypes.CDLL(None)
    child = os.fork()
    if child == 0:
        try:
            # Apart: a system may allow the first and give it no power for the second.
            os._exit(0 if libc.unshare(new_user) == 0 == libc.unshare(new_network) else 1)
        finally:
            os._exit(1)
    return os.waitpid(child, 0)[1] == 0


def _isolate() -> None:
    """To be called before there are other threads."""
    if sys.platform == "linux" and not _sandbox_works():
        # The page is the program's own and only takes pictures of the map from outside.
        os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"


def show_window(program: Program, text: dict[str, str]) -> None:
    from househunter import window  # Qt: only the installed program has it

    window.show(program, text, _packed("house-hunter.png"))


def _free_environment() -> None:
    """What the person opens from here, such as a listing in their browser, must not load
    the libraries packed for this program."""
    if getattr(sys, "frozen", False) and os.name != "nt":
        before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if before:
            os.environ["LD_LIBRARY_PATH"] = before


def _tell_installer() -> None:
    if os.name == "nt":
        import ctypes

        # Never closed: it lasts as long as the program.
        ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX)


def _nowhere_to_print() -> bool:
    if sys.stderr is None:  # a Windows program without a console
        return True
    return bool(getattr(sys, "frozen", False)) and not sys.stderr.isatty()


def _log(path: Path) -> TextIO:
    """What went wrong in the last times the program was open."""
    fresh = not path.exists() or path.stat().st_size > LOG_BYTES
    log = path.open("w" if fresh else "a", encoding="utf-8", buffering=1)
    log.write(f"--- {NAME} {__version__}, {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    return log


def tell(message: str) -> None:
    try:
        from househunter import window

        window.tell(message)
    except Exception:  # noqa: BLE001 - no window to tell it in: the log has it
        print(message, file=sys.stderr)


# --- the installed program checks itself ------------------------------------------------


def check(report: Path) -> int:
    """`--check file`: try, in a folder of its own and with no network, what only the
    packaged program can get wrong. Used on the installed program by the build."""
    results: dict[str, Any] = {}
    here = Path.cwd()
    _isolate()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        try:
            folder = Path(name) / "Vizinhança"
            prepare(folder, shipped_regions())
            program = Program(folder)
            try:
                results["regions"] = sorted(p.name for p in Path("config/regions").glob("*.yaml"))
                for path in ("/", "/app.js", "/app.css", "/leaflet.js"):
                    results[path] = program.app.handle("GET", path, _headers(program), b"").status
                state = program.app.handle("GET", "/api/state", _headers(program), b"")
                results["state"] = state.status
                results["open_again"] = show_open_one(folder)
                job = Job("search", None, [*own_command(), "-c", "config/não há.yaml", "status"])
                job.wait(60)
                results["job"] = {"code": job.code, "lines": list(job.lines)}
                results["window"] = "not tried: no screen"
                if os.name == "nt" or os.environ.keys() & {"DISPLAY", "WAYLAND_DISPLAY"}:
                    from househunter import window

                    icon = _packed("house-hunter.png")
                    results["window"] = window.drawn(program, TEXT["pt-BR"], icon)
                results["sandbox"] = "QTWEBENGINE_DISABLE_SANDBOX" not in os.environ
                results["certificates"] = len(ssl.create_default_context().get_ca_certs())
            finally:
                program.close()
        except Exception:  # noqa: BLE001 - the report is where the build looks
            results["error"] = traceback.format_exc()
        finally:
            os.chdir(here)
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    said = " ".join(results.get("job", {}).get("lines", []))
    good = (
        "error" not in results
        and results["regions"]
        and all(results[k] == 200 for k in ("/", "/app.js", "/app.css", "/leaflet.js", "state"))
        and results["open_again"]
        and results["window"]
        and results["job"]["code"] == 1
        and "não há.yaml" in said
        and results["certificates"] > 0
    )
    return 0 if good else 1


def _headers(program: Program) -> dict[str, str]:
    host = sorted(program.app.hosts)[0]
    return {"Host": host, "X-House-Hunter": program.app.key}


# --- entry -----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "--check":
        return check(Path(argv[1]).absolute())
    text = TEXT["pt-BR"]
    folder = person_folder().absolute()
    program = turn = None
    try:
        _free_environment()
        _isolate()
        folder.mkdir(parents=True, exist_ok=True)
        turn = first_or_shown(folder)
        if turn is None:
            return 0
        if _nowhere_to_print():
            sys.stdout = sys.stderr = _log(folder / LOG_FILE)
        _tell_installer()
        prepare(folder, shipped_regions())
        if file := menu.appimage():
            try:
                menu.follow(file, _packed("house-hunter.png"))
            except (OSError, ValueError) as exc:  # the menu is not worth a program that fails
                print(f"menu entry: {exc}", file=sys.stderr)
        program = Program(folder)
        show_window(program, text)
    except TimeoutError:
        tell(text["silent"])
        return 1
    except Exception as exc:  # noqa: BLE001 - without a terminal, a window has to say it
        if sys.stderr is not None:
            traceback.print_exc()
        log = folder / LOG_FILE
        more = f"\n\n{text['details']} {log}" if log.exists() else ""
        tell(f"{text['failed']}\n\n{exc}{more}")
        return 1
    finally:
        if program is not None:
            program.close()
        if turn is not None:
            turn.close()
    return 0
