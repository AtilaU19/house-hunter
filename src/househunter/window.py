"""The window of the installed program: the page itself, with no other browser.

Made with Qt, whose browser is the same on Windows and on Linux. What the page expects
from a browser is answered here: links to other sites, downloads, questions and leaving
with changes not saved. The page runs as in any browser, with no more access than there.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QEventLoop, QLocale, QSettings, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QOffscreenSurface,
    QOpenGLContext,
    QShortcut,
)
from PySide6.QtWebEngineCore import (
    QWebEngineContextMenuRequest,
    QWebEngineDownloadRequest,
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import delete

from househunter import __version__, menu

NAME = "House Hunter"
FOLDER = "window"  # inside the person's: size of the window, pictures of the map
CACHE_BYTES = 100_000_000
CLOSE_SECONDS = 5  # for a page that no longer answers
SIZE = (1360, 900)
# The colors are the ones of the page (templates/app.css).
STYLE = """
#bar { background: #16231d; }
#bar QLabel { color: #ffffff; }
#bar QPushButton { color: #ffffff; background: transparent; border: 1px solid #a9b8b0;
  border-radius: 6px; padding: 6px 14px; }
#bar QPushButton:hover { background: #2c3d35; }
#bar QPushButton:focus { border: 2px solid #ffffff; padding: 5px 13px; }
#question { background: rgba(22, 35, 29, 115); }
#card { background: #ffffff; border-radius: 12px; }
#card QLabel { color: #16231d; font-size: 16px; }
#card QPushButton { color: #16231d; background: #ffffff; border: 1px solid #728579;
  border-radius: 8px; padding: 8px 16px; font-weight: 600; }
#card QPushButton:hover { background: #f4f7f5; }
#card QPushButton:focus { border: 3px solid #0a5039; padding: 6px 14px; }
#card #main { color: #ffffff; background: #0f6b4c; border-color: #0f6b4c; }
#card #main:hover { background: #0a5039; }
#card #main:focus { border: 3px solid #16231d; }
"""
ONLY_OWN = Qt.FindChildOption.FindDirectChildrenOnly


class Program(Protocol):
    """What the window needs from desktop.Program."""

    address: str
    show: Callable[[], None]

    @property
    def busy(self) -> bool: ...


def _video_works() -> bool:
    if QGuiApplication.platformName() == "offscreen":  # the tests: it only seems to
        return False
    surface, context = QOffscreenSurface(), QOpenGLContext()
    surface.create()
    # Qt may say that it created one that it cannot use.
    if not (context.create() and context.makeCurrent(surface)):
        return False
    context.doneCurrent()
    return True


def application() -> QApplication:
    """The one of this process, made at the first time."""
    if existing := QApplication.instance():
        return existing  # type: ignore[return-value]
    QLocale.setDefault(QLocale("pt-BR"))  # numbers and dates inside the fields
    QApplication.setApplicationName(menu.WINDOW_CLASS)
    QApplication.setApplicationDisplayName(NAME)
    QApplication.setDesktopFileName(menu.ENTRY.stem)
    app = QApplication([NAME])
    if sys.platform == "linux" and not _video_works():
        # No video driver, as in some virtual machines: slower, but it draws.
        os.environ["QT_QUICK_BACKEND"] = "software"
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --disable-gpu".strip()
    app.setStyleSheet(STYLE)
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl+C in a terminal
    return app


class Question(QWidget):
    """A question over the window, as the ones of the page are over the page."""

    def __init__(self, parent: QWidget, question: str, yes: str, no: str):
        super().__init__(parent, objectName="question")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.agreed = False
        self.answered = QEventLoop(self)
        label = QLabel(question, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        refuse, agree = QPushButton(no, objectName="main"), QPushButton(yes)
        refuse.clicked.connect(self.answered.quit)
        agree.clicked.connect(self._agree)
        for button in (refuse, agree):  # for who hears the screen instead of seeing it
            button.setAccessibleDescription(question)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(agree)
        buttons.addWidget(refuse)
        card = QFrame(self, objectName="card")
        inside = QVBoxLayout(card)
        inside.setContentsMargins(24, 24, 24, 20)
        inside.setSpacing(20)
        inside.addWidget(label)
        inside.addLayout(buttons)
        card.setFixedWidth(440)
        QVBoxLayout(self).addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)
        QShortcut(QKeySequence.StandardKey.Cancel, self, self.answered.quit)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QShortcut(key, self, lambda: (self.focusWidget() or refuse).click())
        self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        refuse.setFocus()

    def _agree(self) -> None:
        self.agreed = True
        self.answered.quit()


def ask(window: Window, question: str, yes: str, no: str) -> bool:
    others = [w for w in window.findChildren(QWidget, options=ONLY_OWN) if w.isEnabled()]
    for widget in others:  # neither the mouse nor Tab leave the question
        widget.setEnabled(False)
    shown = window.question = Question(window, question, yes, no)
    try:
        shown.answered.exec()
        return shown.agreed
    finally:
        window.question = None
        shown.hide()
        shown.deleteLater()
        for widget in others:
            widget.setEnabled(True)
        window.view.setFocus()


def tell(message: str) -> None:
    """What went wrong before there was a window."""
    application()
    box = QDialog(objectName="card", windowTitle=NAME)
    label = QLabel(message, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
    label.setFixedWidth(480)
    # To be copied and sent to who can help.
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    button = QPushButton("OK", objectName="main")
    button.clicked.connect(box.accept)
    column = QVBoxLayout(box)
    column.setContentsMargins(24, 24, 24, 20)
    column.setSpacing(20)
    column.addWidget(label)
    column.addWidget(button, 0, Qt.AlignmentFlag.AlignRight)
    label.ensurePolished()  # with its letters, for the text to fit whole
    label.setMinimumHeight(label.heightForWidth(label.width()))
    button.setFocus()
    box.exec()


class Page(QWebEnginePage):
    """Only the program's own page opens here; the rest goes to the person's browser."""

    def __init__(self, profile: QWebEngineProfile, address: str, window: Window):
        super().__init__(profile, window)
        self._home, self._window = QUrl(address), window
        self.newWindowRequested.connect(lambda request: open_outside(request.requestedUrl()))

    def acceptNavigationRequest(self, url: QUrl, kind: Any, main: bool) -> bool:  # noqa: N802
        own = (url.scheme(), url.authority()) == (self._home.scheme(), self._home.authority())
        if not own and kind == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            open_outside(url)
        # A file made by the page itself is downloaded from a "blob:" address.
        return own or url.scheme() == "blob"

    def javaScriptConfirm(self, origin: QUrl, message: str) -> bool:  # noqa: N802
        return self._window.confirm(message)


def _letters(family: str) -> QWebEngineScript:
    """On Linux Qt knows the letters the person chose for the system; its browser does not."""
    script = QWebEngineScript()
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    script.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld)
    names = json.dumps(f"{json.dumps(family, ensure_ascii=False)}, system-ui, sans-serif")
    script.setSourceCode(f"document.documentElement.style.fontFamily = {names}")
    return script


def open_outside(url: QUrl) -> None:
    if url.scheme() in ("http", "https"):
        webbrowser.open(url.toString(QUrl.ComponentFormattingOption.FullyEncoded))


class Window(QWidget):
    asked_to_show = Signal()  # from another thread: the program was opened again

    def __init__(self, program: Program, text: dict[str, str], icon: Path):
        super().__init__()
        self._program, self._text, self._icon = program, text, icon
        self._closing = self._leave = False
        self.question: Question | None = None
        # Of the present attempt to close only: an earlier one must not end this one.
        self._patience = QTimer(self, singleShot=True, interval=CLOSE_SECONDS * 1000)
        self._patience.timeout.connect(self._finish)
        self._broke = float("-inf")
        self._broke_again = False
        own = Path.cwd() / FOLDER  # the program runs in the person's folder
        self._settings = QSettings(str(own / "window.ini"), QSettings.Format.IniFormat)
        self.setWindowTitle(NAME)
        self.setWindowIcon(QIcon(str(icon)))

        profile = QWebEngineProfile(FOLDER, self)
        profile.setPersistentStoragePath(str(own / "page"))
        profile.setCachePath(str(own / "cache"))
        profile.setHttpCacheMaximumSize(CACHE_BYTES)
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
        )
        # The map asks the programs that use it to say who they are.
        profile.setHttpUserAgent(f"{profile.httpUserAgent()} HouseHunter/{__version__}")
        profile.downloadRequested.connect(self._download)
        self.page = Page(profile, program.address, self)
        self.page.windowCloseRequested.connect(self._finish)
        self.page.renderProcessTerminated.connect(self._page_broke)
        if sys.platform == "linux":
            self.page.scripts().insert(_letters(QGuiApplication.font().family()))
        self.view = QWebEngineView(self)
        self.view.setPage(self.page)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)

        self._bar = QWidget(self, objectName="bar")
        self._bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._bar.setLayout(QHBoxLayout())
        self._bar.layout().setContentsMargins(16, 8, 8, 8)
        self._bar.hide()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.view, 1)
        column.addWidget(self._bar)

        for keys, action in (
            (QKeySequence.StandardKey.ZoomIn, lambda: self._zoom(1.1)),
            (QKeySequence("Ctrl+="), lambda: self._zoom(1.1)),
            (QKeySequence.StandardKey.ZoomOut, lambda: self._zoom(1 / 1.1)),
            (QKeySequence("Ctrl+0"), lambda: self.view.setZoomFactor(1)),
            (QKeySequence("Ctrl+Q"), self.close),
        ):
            QShortcut(keys, self, action)
        self.asked_to_show.connect(self._to_front)
        program.show = self.asked_to_show.emit
        QGuiApplication.instance().commitDataRequest.connect(self._system_ends)

        if not self.restoreGeometry(self._settings.value("geometry") or b""):
            free = self.screen().availableSize()
            # Less than the screen: the title and the borders come on top of it.
            self.resize(min(SIZE[0], free.width() - 20), min(SIZE[1], free.height() - 60))
        self.page.load(QUrl(program.address))
        if menu.appimage() and not menu.in_menu() and not self._settings.value("menu"):
            self._offer_menu()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.question:
            self.question.setGeometry(self.rect())

    # --- the bar at the bottom ---

    def say(self, message: str, *actions: tuple[str, Callable[[], Any]]) -> None:
        """A message that does not stop the person. Any of its buttons takes it away."""
        layout = self._bar.layout()
        while item := layout.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        label = QLabel(message, self._bar)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label, 1)
        for name, action in (*actions, (self._text["dismiss"], lambda: None)):
            button = QPushButton(name, self._bar)
            button.clicked.connect(lambda _=False, act=action: (self._bar.hide(), act()))
            layout.addWidget(button)
        self._bar.show()

    def _offer_menu(self) -> None:
        self.say(
            self._text["menu_question"],
            (self._text["menu"], self._add_to_menu),
            (self._text["not_now"], lambda: self._settings.setValue("menu", "no")),
        )

    def _add_to_menu(self) -> None:
        file = menu.appimage()
        try:
            if file is not None:
                menu.add(file, self._icon)
        except OSError as exc:
            self.say(f"{self._text['no_menu']} {exc}")
        else:
            self.say(self._text["in_menu"])

    # --- what the page asks from a browser ---

    def _download(self, request: QWebEngineDownloadRequest) -> None:
        """To the downloads folder, as a browser does; Qt numbers a repeated name."""
        place = QStandardPaths.StandardLocation.DownloadLocation
        folder = Path(QStandardPaths.writableLocation(place) or Path.home())
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            folder = Path.home()
        request.setDownloadDirectory(str(folder))

        def ended() -> None:
            file = folder / request.downloadFileName()
            if request.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                self.say(
                    self._text["saved"].format(name=file.name, folder=folder),
                    (self._text["open_file"], lambda: open_file(file)),
                    (self._text["open_folder"], lambda: open_file(folder)),
                )
            else:
                reason = request.interruptReasonString()
                self.say(f"{self._text['not_saved']} {file.name} ({reason})")

        request.isFinishedChanged.connect(ended)
        request.accept()

    def confirm(self, message: str) -> bool:
        """A question of the page, or the one of a page left with changes not saved."""
        if self.question:  # one at a time: the page waits and may ask again
            return False
        if not self._closing:
            return ask(self, message, self._text["yes"], self._text["no"])
        self._patience.stop()
        self._closing = ask(self, self._text["unsaved"], self._text["discard"], self._text["stay"])
        if self._closing:
            self._patience.start()
        return self._closing

    def _context_menu(self, position: Any) -> None:
        request = self.view.lastContextMenuRequest()
        if request is None:
            return
        shown, action = QMenu(self), QWebEnginePage.WebAction
        can = request.editFlags()
        flag = QWebEngineContextMenuRequest.EditFlag
        text = self._text
        if request.isContentEditable():
            for name, act, allowed in (
                (text["cut"], action.Cut, flag.CanCut),
                (text["copy"], action.Copy, flag.CanCopy),
                (text["paste"], action.Paste, flag.CanPaste),
            ):
                shown.addAction(
                    name, lambda _=False, a=act: self.page.triggerAction(a)
                ).setEnabled(bool(can & allowed))  # fmt: skip
        elif request.selectedText():
            shown.addAction(text["copy"], lambda: self.page.triggerAction(action.Copy))
        if (link := request.linkUrl()).scheme() in ("http", "https"):
            address = link.toString(QUrl.ComponentFormattingOption.FullyEncoded)
            shown.addAction(text["open_link"], lambda: open_outside(link))
            shown.addAction(text["copy_link"], lambda: QGuiApplication.clipboard().setText(address))
        if menu.appimage() and not menu.in_menu():
            shown.addSeparator()
            shown.addAction(text["menu"], self._add_to_menu)
        if not shown.isEmpty():
            shown.exec(self.view.mapToGlobal(position))
        shown.deleteLater()

    def _zoom(self, times: float) -> None:
        self.view.setZoomFactor(max(0.5, min(3.0, self.view.zoomFactor() * times)))

    def _page_broke(self, _status: Any, code: int) -> None:
        """The process that draws the page ended: once it is drawn again, twice in a
        short time it is told, so as not to go on forever."""
        print(f"the page broke: {code}", file=sys.stderr)
        if self._closing:
            self._finish()
        elif time.monotonic() - self._broke > 60:
            self._broke = time.monotonic()
            QTimer.singleShot(0, lambda: self.page.load(QUrl(self._program.address)))
        else:
            self._broke_again = True
            self.say(self._text["broke"])

    # --- showing and leaving ---

    def _to_front(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        if self._leave:
            self._settings.setValue("geometry", self.saveGeometry())
            event.accept()
            return
        event.ignore()
        if self.question or self._closing:
            return
        self._to_front()
        if self._program.busy and not ask(
            self, self._text["sure"], self._text["stop"], self._text["stay"]
        ):
            return
        if self._broke_again:
            self._finish()
            return
        # The page answers by asking about what was not saved, or by agreeing at once.
        self._closing = True
        self.page.triggerAction(QWebEnginePage.WebAction.RequestClose)
        self._patience.start()

    def _system_ends(self, _manager: Any) -> None:
        self._leave = True

    def _finish(self) -> None:
        self._leave = True
        self.close()


def open_file(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def show(program: Program, text: dict[str, str], icon: Path) -> None:
    """Returns when the person closes the window."""
    app = application()
    window = Window(program, text, icon)
    window.show()
    app.exec()
    _end(window)


def drawn(program: Program, text: dict[str, str], icon: Path, seconds: int = 60) -> str:
    """What the page says in the window, once it is drawn: for the program's own check."""
    app = application()
    window = Window(program, text, icon)
    window.show()
    said: list[str] = []
    look = QTimer(window)
    script = "(document.querySelector('main') || {}).innerText || ''"
    look.timeout.connect(lambda: window.page.runJavaScript(script, 0, answer))

    def answer(found: Any) -> None:
        if found and not said:
            said.append(str(found))
            QTimer.singleShot(500, app.quit)

    look.start(300)
    QTimer.singleShot(seconds * 1000, app.quit)
    app.exec()
    _end(window)
    return said[0] if said else ""


def _end(window: Window) -> None:
    """The page before what it was made with, as Qt asks."""
    window._program.show = lambda: None
    window._settings.sync()
    delete(window.view)
    delete(window.page)
    delete(window)
