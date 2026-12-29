"""Leaves out of the program the parts of Qt that the window does not use: from about
580 MB to 340 before compressing."""

import sys
from pathlib import PurePath

from PyInstaller.depend.bindepend import get_imports

PLUGINS = {
    "platforms": ("qwindows", "libqxcb", "libqwayland"),
    "platforminputcontexts": ("libcomposeplatform", "libibusplatform"),  # accents
    "platformthemes": ("libqxdgdesktopportal",),
    "styles": ("",),
    "wayland-decoration-client": ("",),
    "wayland-graphics-integration-client": ("",),
    "wayland-shell-integration": ("",),
    "xcbglintegrations": ("",),
}
LANGUAGES = {"en-US.pak", "pt-BR.pak"}
MODULES = {"QtOpenGL", "QtOpenGLWidgets", "QtQml", "QtQuick", "QtQuickWidgets"}
# Every desktop has these, never older than the ones of the computer that packs. With
# older ones in the package, the video drivers of a newer system do not load.
FROM_THE_SYSTEM = (
    "libstdc++.", "libgcc_s.", "libgbm.", "libasound.", "libX11.", "libX11-xcb.",
    "libfontconfig.", "libfreetype.", "libharfbuzz.", "libexpat.", "libz.", "libuuid.",
    "libglib-2.0.", "libgobject-2.0.", "libgio-2.0.", "libgmodule-2.0.",
    "libdbus-1.", "libsystemd.", "libudev.", "libmount.", "libblkid.", "libselinux.",
    "libbrotli", "libpng16.", "libcap.", "libgcrypt.", "libgpg-error.", "liblz4.", "libpcre.",
    "libXau.", "libXdmcp.", "libbsd.", "libmd.",
)  # fmt: skip


def _wanted(dest: str) -> bool:
    path = PurePath(dest.replace("\\", "/"))
    parts, name = path.parts, path.name
    if "PySide6" not in parts:
        return not (sys.platform == "linux" and name.startswith(FROM_THE_SYSTEM))
    if "qml" in parts:
        return False
    if "plugins" in parts:
        kind = parts[parts.index("plugins") + 1]
        return name.startswith(PLUGINS.get(kind, ())) and "egl-brcm" not in name
    if "translations" in parts:
        return name in LANGUAGES
    return "devtools" not in name and name.split(".")[0] not in MODULES


def _name(dest: str) -> str:
    return PurePath(dest.replace("\\", "/")).name


def _is_library(dest: str) -> bool:
    """Only there because another file needs it."""
    path = PurePath(dest.replace("\\", "/"))
    if sys.platform == "linux":  # beside the program, or in the folder of Qt and linked there
        return ".so" in path.name and (len(path.parts) == 1 or path.parts[-2] == "lib")
    return path.name.startswith("Qt6") and path.suffix == ".dll"


def smaller(analysis) -> None:
    analysis.datas = [entry for entry in analysis.datas if _wanted(entry[0])]
    kept, libraries = [], {}
    for entry in analysis.binaries:
        name = _name(entry[0])
        # The library of Python is opened by the program itself.
        if not _is_library(entry[0]) or name.startswith("libpython"):
            if _wanted(entry[0]):
                kept.append(entry)
        elif _wanted(entry[0]):
            libraries.setdefault(name, []).append(entry)
    for entry in kept:  # grows while it is read
        if entry[2] in ("BINARY", "EXTENSION", "EXECUTABLE"):
            for needed, _ in get_imports(entry[1]):
                kept += libraries.pop(_name(needed), [])
    analysis.binaries = kept
    # The links to what was left out.
    names = {_name(entry[0]) for entry in kept}
    analysis.datas = [e for e in analysis.datas if e[2] != "SYMLINK" or _name(e[1]) in names]
