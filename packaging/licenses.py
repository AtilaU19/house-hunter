"""Writes the licenses of what goes inside the program: licenses.py FILE, after packing."""

import shutil
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution, distributions
from pathlib import Path

# Used to make and to try the program, and not packed with it.
TOOLS = {"pip", "pillow", "setuptools", "wheel", "altgraph", "pefile", "packaging",
         "pyinstaller-hooks-contrib", "pywin32-ctypes", "house-hunter", "pytest", "ruff",
         "iniconfig", "pluggy", "pygments", "colorama", "exceptiongroup", "tomli",
         "typing-extensions", "websocket-client"}  # fmt: skip
QT = """The window is made with Qt and Qt for Python (PySide6, shiboken6), used under the GNU
Lesser General Public License version 3, whose text follows. They are not changed, and
they are separate files of the program that you may replace by your own versions. Their
source is at https://code.qt.io and https://download.qt.io/official_releases/ . The page
is drawn by Qt WebEngine, which has parts of Chromium, under the licenses listed at
https://doc.qt.io/qt-6/qtwebengine-licensing.html .
"""


def section(title: str, *texts: str) -> str:
    return "\n\n".join([f"\n\n{'=' * 80}\n{title}", *texts])


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def of_the_system() -> list[str]:
    """The libraries taken from the Linux that packs, each with its package's license."""
    packages = set()
    for library in Path("dist/House Hunter/_internal").glob("*.so*"):
        for folder in ("/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu"):
            found = subprocess.run(
                ["dpkg", "-S", f"{folder}/{library.name}"], capture_output=True, text=True
            )
            if not found.returncode:
                packages.add(found.stdout.split(":")[0])
                break
    return [
        section(name, read(Path("/usr/share/doc") / name / "copyright"))
        for name in sorted(packages)
    ]


parts = [f"Python {sys.version.split()[0]}\n\n"]
# Beside the program on Windows, in the library elsewhere.
places = [Path(sys.base_prefix), Path(sysconfig.get_path("stdlib"))]
parts.append(read(next(p / "LICENSE.txt" for p in places if (p / "LICENSE.txt").is_file())))
texts = Path(__file__).parent / "licenses"
parts.append(section("Qt", QT, read(texts / "LGPL-3.0.txt"), read(texts / "GPL-3.0.txt")))
for name in sorted({d.metadata["Name"].lower().replace("_", "-") for d in distributions()} - TOOLS):
    found = distribution(name)
    own = [
        read(Path(found.locate_file(f)))
        for f in found.files or []
        if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))
    ]
    terms = found.metadata.get("License-Expression") or found.metadata.get("License")
    parts.append(section(f"{name} {found.version} ({terms or 'see below'})", *own))
if shutil.which("dpkg"):
    parts += of_the_system()
Path(sys.argv[1]).write_text("".join(parts), encoding="utf-8")
