# pyinstaller packaging/house-hunter.spec
# One folder with two programs: the window and the commands it runs. For the system it
# runs on: Windows (windows/) or Linux (linux/).
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

here = Path(SPECPATH)
sys.path.insert(0, str(here))
from smaller import smaller  # noqa: E402

root = here.parent
common = {
    "pathex": [str(root / "src")],
    "runtime_hooks": [str(here / "certificates.py")],
    "hiddenimports": ["certifi"],
}
data = collect_data_files("househunter") + [
    # By name: a search of the person's own must never be packed.
    (str(root / "config" / "regions" / "porto_alegre.yaml"), "regions"),
    (str(here / "house-hunter.ico"), "."),
    (str(here / "house-hunter.png"), "."),
    (str(root / "LICENSE"), "."),
]
window = Analysis([str(here / "open.py")], datas=data, excludes=["tkinter"], **common)
command = Analysis(
    [str(here / "command.py")], datas=data, excludes=["tkinter", "PySide6"], **common
)
smaller(window)
smaller(command)
icon = str(here / "house-hunter.ico")
programs = [
    EXE(
        PYZ(a.pure), a.scripts, exclude_binaries=True, name=name, console=console,
        icon=icon, upx=False,
    )
    for a, name, console in ((window, "HouseHunter", False), (command, "house-hunter", True))
]
COLLECT(
    *programs, window.binaries, window.datas, command.binaries, command.datas,
    name="House Hunter", upx=False,
)
