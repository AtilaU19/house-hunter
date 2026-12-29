# pyinstaller packaging/windows/house-hunter.spec
# One folder with two programs: the window and the commands it runs.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

here = Path(SPECPATH)
root = here.parents[1]
common = {
    "pathex": [str(root / "src")],
    "runtime_hooks": [str(here / "certificates.py")],
    "hiddenimports": ["certifi"],
}
data = collect_data_files("househunter") + [
    # By name: a search of the person's own must never be packed.
    (str(root / "config" / "regions" / "porto_alegre.yaml"), "regions"),
    (str(here / "house-hunter.ico"), "."),
    (str(root / "LICENSE"), "."),
]
window = Analysis([str(here / "open.py")], datas=data, **common)
command = Analysis(
    [str(here / "command.py")], datas=data, excludes=["tkinter"], **common
)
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
