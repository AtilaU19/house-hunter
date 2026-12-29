"""The entry of House Hunter in the applications menu of a Linux desktop.

An AppImage is a single file that is not installed anywhere, so the menu does not know
it. Only when the person asks, two files are written in their own folders; afterwards
the entry follows the file that was opened last, so that a newer one takes its place.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

ENTRY = Path("applications/house-hunter.desktop")
ICON = Path("icons/hicolor/256x256/apps/house-hunter.png")
WINDOW_CLASS = "House-hunter"


def appimage() -> Path | None:
    """The file the person opened, or None when it is not an AppImage."""
    path = os.environ.get("APPIMAGE")
    # A line break in the name would break the entry in two.
    return Path(path) if path and path.isprintable() and Path(path).is_file() else None


def _base() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _command(path: Path) -> str:
    """An Exec value: quoted as the desktop entry specification asks."""
    text = str(path)
    for special in ("\\", '"', "`", "$"):
        text = text.replace(special, "\\" + special)
    # The value is itself a string where a backslash is written twice; % is a field code.
    return '"' + text.replace("\\", "\\\\").replace("%", "%%") + '"'


def entry(path: Path) -> str:
    escaped = str(path).replace("\\", "\\\\")
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Name=House Hunter",
            "Comment=Find a home to rent or buy",
            "Comment[pt_BR]=Encontre um imóvel para alugar ou comprar",
            f"Exec={_command(path)}",
            f"TryExec={escaped}",
            "Icon=house-hunter",
            "Categories=Office;",
            "Terminal=false",
            f"StartupWMClass={WINDOW_CLASS}",
            "",
        ]
    )


def in_menu() -> bool:
    return (_base() / ENTRY).is_file()


def add(path: Path, icon: Path) -> None:
    target, picture = _base() / ENTRY, _base() / ICON
    for folder in (target.parent, picture.parent):
        folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(icon, picture)
    target.write_text(entry(path), encoding="utf-8")


def follow(path: Path, icon: Path) -> None:
    """Point an entry that exists to the file just opened."""
    if in_menu() and (_base() / ENTRY).read_text(encoding="utf-8") != entry(path):
        add(path, icon)
