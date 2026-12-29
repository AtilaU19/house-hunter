"""The window of the installed program, with its real browser and no screen. Runs where Qt
is installed: the builds of Windows and Linux do it, the other tests do not need it."""

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWebEngineWidgets")

from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer, QUrl  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWebEngineCore import QWebEnginePage  # noqa: E402
from PySide6.QtWidgets import QLabel, QPushButton  # noqa: E402

from househunter import desktop, menu, window  # noqa: E402

TEXT = desktop.TEXT["pt-BR"]
ICON = desktop._packed("house-hunter.png")
MAIN = "(document.querySelector('main') || {}).innerText"


def wait(milliseconds):
    """As in the program: QTest.qWait would not let the server's threads answer."""
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def until(test, seconds=15):
    end = time.monotonic() + seconds
    while not (found := test()) and time.monotonic() < end:
        wait(30)
    return found


@pytest.fixture
def opened(tmp_path, loopback, monkeypatch):
    """The window of a new person: what it asked, and what it opened outside."""
    folder = tmp_path / "Usuário de Teste"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)  # Program changes it: put back at the end
    monkeypatch.delenv("APPIMAGE", raising=False)
    desktop._isolate()
    desktop.prepare(folder, desktop.shipped_regions())
    program = desktop.Program(folder)
    window.application()
    made = []

    def make():
        while made:  # one at a time, as for a person
            window._end(made.pop())
        shown = window.Window(program, TEXT, ICON)
        shown.asked, shown.outside, shown.answers = [], [], []
        shown.program = program
        monkeypatch.setattr(window.webbrowser, "open", shown.outside.append)

        def ask(_parent, question, _yes, _no):
            shown.asked.append(question)
            return shown.answers.pop(0)

        monkeypatch.setattr(window, "ask", ask)
        shown.show()
        made.append(shown)
        assert until(lambda: run(shown, MAIN))
        return shown

    yield make
    for shown in made:
        window._end(shown)
    program.close()


def run(shown, script):
    """The value of a script in the page."""
    found = []
    shown.page.runJavaScript(script, 0, found.append)
    until(lambda: found, 5)
    return found[0] if found else None


def click(shown):
    """What tells a browser that a person used the page."""
    QTest.mouseClick(shown.view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
    wait(100)


def bar(shown):
    if not shown._bar.isVisible():
        return "", {}
    labels = [w.text() for w in shown._bar.findChildren(QLabel) if w.isVisible()]
    return " ".join(labels), {
        b.text(): b for b in shown._bar.findChildren(QPushButton) if b.isVisible()
    }


def test_other_sites_open_in_the_browser_of_the_person(opened):
    shown = opened()
    own = shown.page.url()
    go = "document.body.append(Object.assign(document.createElement('a'), {href: %r, target: %r}));"
    go += "document.body.lastChild.click()"
    for address, target in (
        ("https://a.example/x?a=1&b=%C3%A3", "_blank"),
        ("https://b.example/", ""),
        ("file:///etc/passwd", "_blank"),
        ("file:///etc/passwd", ""),
    ):
        run(shown, go % (address, target))
        wait(200)
    assert shown.outside == ["https://a.example/x?a=1&b=%C3%A3", "https://b.example/"]
    run(shown, "location = 'https://c.example/'")
    wait(300)
    assert shown.page.url() == own  # the window never leaves the program


def test_a_file_goes_to_the_downloads_and_the_window_says_so(opened, tmp_path, monkeypatch):
    downloads = tmp_path / "Transferências"
    monkeypatch.setattr(
        window.QStandardPaths, "writableLocation", staticmethod(lambda _: str(downloads))
    )
    files = []
    monkeypatch.setattr(window, "open_file", files.append)
    shown = opened()
    save = """(() => { const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob(['ok'])); a.download = 'Minha-busca.xlsx'; a.click();
    })()"""
    for name in ("Minha-busca.xlsx", "Minha-busca (1).xlsx"):
        shown._bar.hide()
        run(shown, save)
        assert until(lambda: bar(shown)[0])
        assert bar(shown)[0] == TEXT["saved"].format(name=name, folder=downloads)
        assert (downloads / name).read_text() == "ok"
    bar(shown)[1][TEXT["open_file"]].click()
    assert files == [downloads / "Minha-busca (1).xlsx"] and not shown._bar.isVisible()


def test_it_closes_at_once_when_there_is_nothing_to_lose(opened):
    shown = opened()
    click(shown)
    shown.close()
    assert until(lambda: not shown.isVisible(), 3) and not shown.asked


def test_what_was_not_saved_is_asked_about(opened, monkeypatch):
    monkeypatch.setattr(window, "CLOSE_SECONDS", 1)
    shown = opened()
    click(shown)
    run(shown, "addEventListener('beforeunload', (e) => e.preventDefault())")
    for answer in (False, False, True):
        shown.answers.append(answer)
        shown.close()
        assert until(lambda: not shown.answers)
        assert not shown._patience.isActive() or answer
        assert until(lambda: not shown.isVisible(), 2) is answer
    assert shown.asked == [TEXT["unsaved"]] * 3


def test_a_search_is_not_stopped_without_asking(opened, monkeypatch):
    shown = opened()
    monkeypatch.setattr(type(shown.program), "busy", True)
    shown.answers.append(False)
    shown.close()
    assert shown.isVisible() and shown.asked == [TEXT["sure"]]
    shown.answers.append(True)
    shown.close()
    assert until(lambda: not shown.isVisible())


@pytest.mark.parametrize(
    ("keys", "agreed"),
    [("Escape", False), ("Return", False), ("Space", False), ("Tab Return", True)],
)
def test_a_question_is_answered_with_the_keyboard(opened, monkeypatch, keys, agreed):
    real = window.ask
    shown = opened()
    monkeypatch.setattr(window, "ask", real)

    seen = []

    def press():
        seen.append(shown.view.isEnabled())
        shown.resize(900, 700)
        seen.append(shown.question.size() == shown.size())
        shown.close()  # meanwhile: the question goes on
        seen.append(shown.confirm("another?"))
        for key in keys.split():
            QTest.keyClick(shown.windowHandle(), Qt.Key[f"Key_{key}"])

    QTimer.singleShot(300, press)
    late = QTimer(shown, singleShot=True, interval=5000)
    late.timeout.connect(lambda: shown.question.answered.quit())
    late.start()
    assert window.ask(shown, "?", "a", "b") is agreed
    assert late.isActive(), "no key answered it"
    late.stop()
    assert seen == [False, True, False]
    assert shown.view.isEnabled() and shown.isVisible() and shown.question is None


def test_a_question_of_the_page_is_in_the_language_of_the_program(opened):
    shown = opened()
    shown.answers += [True, False]
    assert run(shown, "confirm('Descartar?')") is True
    assert run(shown, "confirm('Descartar?')") is False
    assert shown.asked == ["Descartar?"] * 2


def test_a_page_that_no_longer_answers_still_closes(opened, monkeypatch):
    monkeypatch.setattr(window, "CLOSE_SECONDS", 1)
    shown = opened()
    shown.page.runJavaScript("for (;;);")
    wait(200)
    shown.close()
    assert until(lambda: not shown.isVisible(), 5) and not shown.asked


def test_a_page_that_breaks_is_drawn_again(opened):
    shown = opened()
    run(shown, "document.title = 'before'")
    shown.page.load(QUrl("chrome://crash"))
    assert until(lambda: shown._broke > 0), "the page did not break"
    assert until(lambda: "before" != run(shown, "document.title"))
    assert until(lambda: run(shown, MAIN))
    shown._page_broke(QWebEnginePage.RenderProcessTerminationStatus.CrashedTerminationStatus, 1)
    assert bar(shown)[0] == TEXT["broke"]


def test_opened_again_the_window_comes_back(opened):
    shown = opened()
    shown.showMinimized()
    assert desktop.show_open_one(window.Path.cwd())
    assert until(lambda: not shown.isMinimized() and shown.isVisible())


def test_the_menu_is_offered_until_the_person_answers(opened, tmp_path, monkeypatch):
    file = tmp_path / "House Hunter.AppImage"
    file.touch()
    monkeypatch.setenv("APPIMAGE", str(file))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    first = opened()
    assert bar(first)[0] == TEXT["menu_question"]
    bar(first)[1][TEXT["dismiss"]].click()
    second = opened()
    bar(second)[1][TEXT["not_now"]].click()
    third = opened()
    assert not bar(third)[0] and not menu.in_menu()
    third._add_to_menu()
    assert bar(third)[0] == TEXT["in_menu"] and menu.in_menu()


def test_without_a_video_driver_the_page_is_still_drawn(opened):
    if window._video_works():
        pytest.skip("this screen has one")
    shown = opened()

    def colors():
        picture = shown.view.grab().toImage().scaled(60, 40)
        return {picture.pixel(x, y) for x in range(60) for y in range(40)}

    assert until(lambda: len(colors()) > 5)


def test_the_right_button_copies_and_pastes(opened, monkeypatch):
    shown = opened()
    names, done = [], []

    class Menu(window.QMenu):  # chosen at once, instead of waiting for a person
        def exec(self, _place):
            names.extend(a.text() for a in self.actions())
            next(a for a in self.actions() if a.text() == TEXT["paste"]).trigger()

    monkeypatch.setattr(window, "QMenu", Menu)
    monkeypatch.setattr(shown.page, "triggerAction", done.append)

    # The real menu over a field with the mouse, which only the browser can ask for.
    run(
        shown,
        """(() => { const i = document.createElement('textarea');
        i.style = 'position:fixed;inset:0;z-index:9;width:100%'; document.body.append(i);
        i.focus(); })()""",
    )
    window.QGuiApplication.clipboard().setText("x")
    wait(300)
    QTest.mouseClick(shown.view.focusProxy(), Qt.MouseButton.RightButton, pos=QPoint(200, 200))
    assert until(lambda: done, 5)
    assert done == [QWebEnginePage.WebAction.Paste]
    assert names == [TEXT["cut"], TEXT["copy"], TEXT["paste"]]


def test_the_page_says_which_program_it_is_and_uses_the_language_of_the_person(opened):
    shown = opened()
    assert " HouseHunter/" in run(shown, "navigator.userAgent")
    assert run(shown, "navigator.language").startswith("pt")
    if sys.platform == "linux":
        family = window.QGuiApplication.font().family()
        assert family in run(shown, "getComputedStyle(document.body).fontFamily")
