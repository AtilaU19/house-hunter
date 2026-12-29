"""The installed program without its window: folder, regions and one program at a time."""

import http.client
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from househunter import desktop
from househunter.app import OPEN_HEADER, own_command
from househunter.desktop import (
    Program,
    Turn,
    first_or_shown,
    mark,
    person_folder,
    prepare,
    show_open_one,
)


@pytest.fixture
def shipped(tmp_path):
    folder = tmp_path / "shipped"
    folder.mkdir()
    (folder / "city.yaml").write_text("first", encoding="utf-8")
    return folder


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "Usuário de Teste"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)  # Program changes it: put back at the end
    return folder


@pytest.fixture
def program(home, shipped, loopback):
    prepare(home, shipped)
    shown = []
    opened = Program(home, show=shown.append)
    opened.shown = shown
    yield opened
    opened.close()


def test_an_update_renews_only_the_regions_the_person_did_not_change(home, shipped):
    prepare(home, shipped)
    regions = home / "config" / "regions"
    (regions / "mine.yaml").write_text("mine", encoding="utf-8")
    (shipped / "city.yaml").write_text("second", encoding="utf-8")
    prepare(home, shipped)
    assert (regions / "city.yaml").read_text(encoding="utf-8") == "second"
    (regions / "city.yaml").write_text("changed by hand", encoding="utf-8")
    (shipped / "city.yaml").write_text("third", encoding="utf-8")
    prepare(home, shipped)
    prepare(home, shipped)
    assert (regions / "city.yaml").read_text(encoding="utf-8") == "changed by hand"
    assert (regions / "mine.yaml").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("record", ["", "[1]", "{"])
def test_a_lost_record_never_replaces_a_region(home, shipped, record):
    prepare(home, shipped)
    regions = home / "config" / "regions"
    (regions / "city.yaml").write_text("changed by hand", encoding="utf-8")
    (regions / desktop.SHIPPED).write_text(record, encoding="utf-8")
    prepare(home, shipped)
    assert (regions / "city.yaml").read_text(encoding="utf-8") == "changed by hand"


def test_the_region_of_the_repository_is_the_one_shipped():
    assert (desktop.shipped_regions() / "porto_alegre.yaml").is_file()


def test_the_searches_live_apart_from_the_program(monkeypatch, tmp_path):
    monkeypatch.delenv(desktop.FOLDER_ENV, raising=False)
    monkeypatch.setenv("LOCALAPPDATA" if os.name == "nt" else "XDG_DATA_HOME", str(tmp_path))
    assert person_folder().parent == tmp_path
    monkeypatch.setenv(desktop.FOLDER_ENV, str(tmp_path / "other"))
    assert person_folder() == tmp_path / "other"


def test_only_one_program_is_open_for_a_folder(home):
    first, second = Turn(home), Turn(home)
    assert first.take() and not second.take()
    first.close()
    assert second.take()
    second.close()


def wait_for(test):
    end = time.monotonic() + 5
    while not test() and time.monotonic() < end:
        time.sleep(0.02)
    return test()


def test_opened_again_it_shows_the_page_of_the_first(program, home):
    held = Turn(home)
    assert held.take()
    assert first_or_shown(home, 5) is None
    held.close()
    assert wait_for(lambda: len(program.shown) == 1)
    assert program.shown[0].startswith("http://127.0.0.1:") and "?key=" in program.shown[0]
    assert not program.busy


def test_opened_again_it_waits_for_the_first_to_answer(home, shipped, loopback):
    (home / desktop.PORT_FILE).write_text("1", encoding="ascii")  # of a program that ended
    assert not show_open_one(home)
    held = Turn(home)
    assert held.take()
    with pytest.raises(TimeoutError):
        first_or_shown(home, 0.1)
    prepare(home, shipped)
    opened = []
    late = threading.Timer(0.5, lambda: opened.append(Program(home, show=lambda _: None)))
    late.start()
    assert first_or_shown(home, 10) is None
    opened[0].close()
    held.close()


def test_opened_while_the_first_is_closing_it_takes_its_place(home):
    held = Turn(home)
    assert held.take()
    threading.Timer(0.4, held.close).start()
    turn = first_or_shown(home, 10)
    assert turn is not None
    turn.close()


def test_a_region_open_in_another_program_does_not_stop_the_start(home, shipped, monkeypatch):
    prepare(home, shipped)
    (shipped / "city.yaml").write_text("second", encoding="utf-8")
    real = desktop.os.replace

    def busy(draft, target):
        if target.name == "city.yaml":
            raise PermissionError(target)
        real(draft, target)

    with monkeypatch.context() as patch:
        patch.setattr(desktop.os, "replace", busy)
        prepare(home, shipped)
    prepare(home, shipped)
    assert (home / "config/regions/city.yaml").read_text(encoding="utf-8") == "second"


def test_the_log_keeps_the_last_times_and_does_not_grow_forever(tmp_path, monkeypatch):
    path = tmp_path / desktop.LOG_FILE
    for _ in range(2):
        desktop._log(path).close()
    assert path.read_text(encoding="utf-8").count("---") == 2
    monkeypatch.setattr(desktop, "LOG_BYTES", 10)
    desktop._log(path).close()
    assert path.read_text(encoding="utf-8").count("---") == 1


def ask(program, headers, method="POST"):
    link = http.client.HTTPConnection("127.0.0.1", program.server.server_address[1], timeout=5)
    link.request(method, "/open", headers=headers)
    reply = link.getresponse()
    return reply.status, reply.read()


def test_only_the_same_folder_may_ask_for_the_page(program, home, tmp_path):
    key = program.app.key.encode()
    assert ask(program, {OPEN_HEADER: mark(home)}) == (204, b"")
    for headers in ({}, {OPEN_HEADER: mark(tmp_path)}, {OPEN_HEADER: "\xe9"},
                    {OPEN_HEADER: mark(home), "Host": "a.example"}):  # fmt: skip
        status, body = ask(program, headers)
        assert status == 403 and key not in body
    # What a browser asks before letting another site send the header.
    assert ask(program, {"Origin": "https://a.example"}, "OPTIONS")[0] == 501


def test_the_commands_run_in_the_program_that_was_installed(monkeypatch, tmp_path):
    assert own_command() == [sys.executable, "-m", "househunter"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "HouseHunter.exe"))
    name = "house-hunter.exe" if os.name == "nt" else "house-hunter"
    assert own_command() == [str(tmp_path / name)]


def test_the_window_has_the_same_texts_in_both_languages():
    assert desktop.TEXT["en"].keys() == desktop.TEXT["pt-BR"].keys()


@pytest.fixture
def started(home, loopback, monkeypatch):
    """main() of a person: what it showed in the browser, in windows and as errors."""
    seen = {"pages": [], "windows": [], "errors": []}
    monkeypatch.setenv(desktop.FOLDER_ENV, str(home))
    monkeypatch.setattr(desktop.webbrowser, "open", seen["pages"].append)
    monkeypatch.setattr(desktop, "tell", seen["errors"].append)
    return seen


def test_the_program_opens_its_page_and_closes_with_the_window(started, home, monkeypatch):
    def window(program, _text):
        started["windows"].append(program)
        program.show()
        assert desktop.main([]) == 0  # opened again meanwhile
        assert wait_for(lambda: len(started["pages"]) == 2)

    monkeypatch.setattr(desktop, "show_window", window)
    assert desktop.main([]) == 0
    assert len(started["windows"]) == 1 and not started["errors"]
    assert not show_open_one(home)
    turn = Turn(home)
    assert turn.take()
    turn.close()


def test_a_start_that_fails_is_told_in_a_window(started, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(desktop, "Program", fail)
    assert desktop.main([]) == 1
    assert "disk full" in started["errors"][0] and not started["pages"]


def test_the_guide_names_the_buttons_as_they_are():
    root = Path(desktop.__file__).parents[2]
    page = json.loads((root / "src/househunter/templates/app_text.json").read_text("utf-8"))
    names = [page["pt-BR"][k] for k in ("run_search", "save_search", "files", "other_city",
                                        "add_city", "continue")]  # fmt: skip
    names += [desktop.TEXT["pt-BR"][k] for k in ("show", "close")]
    for guide in ("windows.md", "windows.pt-BR.md", "linux.md", "linux.pt-BR.md"):
        text = " ".join((root / "docs" / guide).read_text(encoding="utf-8").split())
        assert [n for n in names if f"**{n}**" not in text] == []


def test_without_a_screen_the_page_is_not_left_open(started, monkeypatch):
    def no_screen(*_args, **_kwargs):
        raise RuntimeError("no display")

    monkeypatch.setattr(desktop, "show_window", no_screen)
    assert desktop.main([]) == 1
    assert "no display" in started["errors"][0] and not started["pages"]


def test_a_menu_that_cannot_be_written_does_not_stop_the_start(started, tmp_path, monkeypatch):
    def busy(*_args):
        raise PermissionError("read-only")

    monkeypatch.setenv("APPIMAGE", str(Path(__file__)))
    monkeypatch.setattr(desktop.menu, "follow", busy)
    monkeypatch.setattr(desktop, "show_window", lambda *_: started["windows"].append(1))
    assert desktop.main([]) == 0
    assert started["windows"] and not started["errors"]
