"""Writes the licenses of what goes inside the installer: licenses.py FILE."""

import sys
from importlib.metadata import distribution, distributions
from pathlib import Path

TOOLS = {"pip", "pillow", "setuptools", "wheel", "altgraph", "pefile", "packaging",
         "pyinstaller-hooks-contrib", "pywin32-ctypes", "house-hunter"}  # fmt: skip

parts = [f"Python {sys.version.split()[0]}\n\n"]
parts.append((Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8", errors="replace"))
for name in sorted({d.metadata["Name"].lower() for d in distributions()} - TOOLS):
    found = distribution(name)
    texts = [
        Path(found.locate_file(f)).read_text(encoding="utf-8", errors="replace")
        for f in found.files or []
        if f.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE"))
    ]
    title = f"{name} {found.version} ({found.metadata.get('License-Expression') or found.metadata.get('License') or 'see below'})"  # noqa: E501
    parts.append("\n\n".join([f"\n\n{'=' * 80}\n{title}", *texts]))
Path(sys.argv[1]).write_text("".join(parts), encoding="utf-8")
