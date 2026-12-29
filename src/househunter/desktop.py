"""House Hunter as an installed program: a small window, no terminal.

The window says that the program is open, opens the page and closes everything. The
page, the runs and the files are the ones of `house-hunter app`; what changes is where
they live: a folder of the person's own, apart from the program, which an update or an
uninstall does not touch.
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
import webbrowser
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, TextIO

from househunter import __version__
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
        "open": "O House Hunter está aberto.",
        "where": "Ele aparece no seu navegador.",
        "idle": "Nenhuma busca em andamento.",
        "running": "Busca em andamento. Deixe esta janela aberta;\n"
        "a página do navegador pode ser fechada.",
        "show": "Abrir a página",
        "close": "Fechar o House Hunter",
        "sure": "Há uma busca em andamento. Parar a busca e fechar?",
        "failed": "O House Hunter não conseguiu abrir.",
        "details": "Detalhes em",
        "silent": "O House Hunter já está aberto, mas não responde. Feche-o e abra de novo.",
    },
    "en": {
        "open": "House Hunter is open.",
        "where": "It shows in your browser.",
        "idle": "No search is running.",
        "running": "A search is running. Keep this window open;\n"
        "the page of the browser can be closed.",
        "show": "Open the page",
        "close": "Close House Hunter",
        "sure": "A search is running. Stop it and close?",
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

    def __init__(self, folder: Path, *, language: str = "pt-BR", show: Callable[[str], Any]):
        # The search files name their data folders relative to the one the program runs in.
        os.chdir(folder)
        self.app = App(Path("config"), language=language)
        self.server: ThreadingHTTPServer = _server(self.app, None)
        port = self.server.server_address[1]
        self._address, self._show = self.app.address(port), show
        self.app.open_mark, self.app.on_open = mark(folder), self.show
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        (folder / PORT_FILE).write_text(str(port), encoding="ascii")

    def show(self) -> None:
        threading.Thread(target=self._show, args=(self._address,), daemon=True).start()

    @property
    def busy(self) -> bool:
        return self.app.job is not None and self.app.job.running

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.close()


# --- the window ------------------------------------------------------------------------


def _sharp() -> None:
    """Windows draws the window itself blurred on dense screens unless told not to."""
    if os.name == "nt":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


def show_window(program: Program, text: dict[str, str]) -> None:
    """Returns when the person closes it."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title(NAME)
    root.resizable(False, False)
    icon = Path(getattr(sys, "_MEIPASS", "")) / "house-hunter.ico"
    if os.name == "nt" and icon.is_file():
        root.iconbitmap(default=str(icon))
    box = ttk.Frame(root, padding=24)
    box.grid()
    ttk.Label(box, text=text["open"], font=("Segoe UI", 13, "bold")).grid(sticky="w")
    ttk.Label(box, text=text["where"], font=("Segoe UI", 10)).grid(sticky="w", pady=(4, 12))
    status = ttk.Label(box, text=text["idle"], font=("Segoe UI", 10))
    status.grid(sticky="w", pady=(0, 16))
    show = ttk.Button(box, text=text["show"], command=program.show, default="active")
    show.grid(sticky="ew", ipady=4)

    def leave() -> None:
        if not program.busy or messagebox.askyesno(NAME, text["sure"], parent=root):
            root.destroy()

    ttk.Button(box, text=text["close"], command=leave).grid(sticky="ew", ipady=4, pady=(8, 0))
    root.protocol("WM_DELETE_WINDOW", leave)
    root.bind("<Return>", lambda _: program.show())
    show.focus_set()

    def watch() -> None:
        status.configure(text=text["running" if program.busy else "idle"])
        root.after(1000, watch)

    watch()
    root.mainloop()


def _tell_installer() -> None:
    if os.name == "nt":
        import ctypes

        # Never closed: it lasts as long as the program.
        ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX)


def _log(path: Path) -> TextIO:
    """What went wrong in the last times the program was open."""
    fresh = not path.exists() or path.stat().st_size > LOG_BYTES
    log = path.open("w" if fresh else "a", encoding="utf-8", buffering=1)
    log.write(f"--- {NAME} {__version__}, {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    return log


def tell(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(NAME, message, parent=root)
        root.destroy()
    except Exception:  # noqa: BLE001 - no window to tell it in: the log has it
        print(message, file=sys.stderr)


# --- the installed program checks itself ------------------------------------------------


def check(report: Path) -> int:
    """`--check file`: try, in a folder of its own and with no network, what only the
    packaged program can get wrong. Used on the installed program by the build."""
    results: dict[str, Any] = {}
    here = Path.cwd()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        try:
            folder = Path(name) / "Vizinhança"
            prepare(folder, shipped_regions())
            opened: list[str] = []
            program = Program(folder, show=opened.append)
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
    _sharp()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            turn = first_or_shown(folder)
        except TimeoutError:
            tell(text["silent"])
            return 1
        if turn is None:
            return 0
        if sys.stderr is None:  # a program with a window has nowhere to print
            sys.stdout = sys.stderr = _log(folder / LOG_FILE)
        _tell_installer()
        prepare(folder, shipped_regions())
        program = Program(folder, show=webbrowser.open)
    except Exception as exc:  # noqa: BLE001 - without a terminal, a window has to say it
        if sys.stderr is not None:
            traceback.print_exc()
        log = folder / LOG_FILE
        tell(
            f"{text['failed']}\n\n{exc}" + (f"\n\n{text['details']} {log}" if log.exists() else "")
        )
        return 1
    try:
        program.show()
        show_window(program, text)
    finally:
        program.close()
        turn.close()
    return 0
