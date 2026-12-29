"""The entry of the AppImage in the applications menu."""

import os

import pytest

from househunter import menu


@pytest.fixture
def place(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"picture")
    return tmp_path


def test_only_an_appimage_is_offered_to_the_menu(place, monkeypatch):
    monkeypatch.delenv("APPIMAGE", raising=False)
    assert menu.appimage() is None
    monkeypatch.setenv("APPIMAGE", str(place / "gone"))
    assert menu.appimage() is None
    if os.name != "nt":
        (place / "a\nb").write_bytes(b"")
        monkeypatch.setenv("APPIMAGE", str(place / "a\nb"))
        assert menu.appimage() is None
    monkeypatch.setenv("APPIMAGE", str(place / "icon.png"))
    assert menu.appimage() == place / "icon.png"


def test_the_entry_is_written_when_asked_and_follows_the_file(place):
    first, second = place / "a.AppImage", place / "b.AppImage"
    entry = place / "share" / menu.ENTRY
    menu.follow(first, place / "icon.png")
    assert not menu.in_menu() and not entry.exists()
    menu.add(first, place / "icon.png")
    assert menu.in_menu() and (place / "share" / menu.ICON).read_bytes() == b"picture"
    menu.follow(second, place / "icon.png")
    assert "b.AppImage" in entry.read_text(encoding="utf-8")
    assert "a.AppImage" not in entry.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="paths of Linux")
def test_a_path_with_special_characters_is_quoted(tmp_path):
    lines = menu.entry(tmp_path / 'Meus "apps" 100% $x').splitlines()
    [command] = [line for line in lines if line.startswith("Exec=")]
    assert command == f'Exec="{tmp_path}/Meus \\\\"apps\\\\" 100%% \\\\$x"'
