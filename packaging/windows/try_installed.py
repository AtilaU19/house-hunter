"""Installs dist/House-Hunter-Setup.exe on this Windows and uses it as a person would:
opens it, opens it twice, closes it, updates it and removes it. For a disposable
computer (the build): it removes the program at the end."""

import http.client
import json
import os
import subprocess
import sys
import time
from pathlib import Path

LOCAL = Path(os.environ["LOCALAPPDATA"])
PROGRAM = LOCAL / "Programs" / "House Hunter"
WINDOW, COMMAND = PROGRAM / "HouseHunter.exe", PROGRAM / "house-hunter.exe"
PERSON = LOCAL / "House Hunter"
SHOTS = Path("dist/shots")


def until(what, test, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            print(f"ok    {what}", flush=True)
            return
        time.sleep(0.5)
    sys.exit(f"FAIL  {what}")


def setup():
    file = Path("dist/House-Hunter-Setup.exe")
    return subprocess.run([file, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]).returncode


def install():
    if setup():
        sys.exit("FAIL  the installer")
    until("installed", lambda: WINDOW.is_file() and COMMAND.is_file())


def answers():
    try:
        link = http.client.HTTPConnection(
            "127.0.0.1", int((PERSON / "port").read_text()), timeout=3
        )
        link.request("GET", "/")
        return link.getresponse().status == 200
    except (OSError, ValueError):
        return False


def picture(name):
    from PIL import ImageGrab

    SHOTS.mkdir(parents=True, exist_ok=True)
    ImageGrab.grab().save(SHOTS / f"{name}.png")


if PERSON.exists():
    sys.exit(f"{PERSON} exists: this script is for a disposable computer")
install()

extra = [p for p in PROGRAM.rglob("*.yaml") if p.parts[-2:] != ("regions", "porto_alegre.yaml")]
if extra or list(PROGRAM.rglob("*.sqlite")) or list(PROGRAM.rglob("*.xlsx")):
    sys.exit(f"FAIL  the program carries data: {extra}")

report = Path("dist/check.json").absolute()
code = subprocess.run([WINDOW, "--check", report], timeout=180).returncode
print(report.read_text(encoding="utf-8"))
if code:
    sys.exit("FAIL  the program's own check")

first = subprocess.Popen([WINDOW])
until("the page answers", answers)
time.sleep(12)  # the browser of a new computer takes its time
picture("page")
subprocess.run(["taskkill", "/F", "/IM", "msedge.exe"], capture_output=True)
time.sleep(2)
picture("window")
if first.poll() is not None:
    sys.exit("FAIL  the program closed by itself")
second = subprocess.run([WINDOW], timeout=60).returncode
if second:
    sys.exit("FAIL  opening it twice")
print("ok    opening it twice shows the first one")

if not setup() or not answers():
    sys.exit("FAIL  updating an open program must be refused")
print("ok    the update waits for the program to be closed")

search = PERSON / "config" / "local.yaml"
search.write_text("a search of the person\n", encoding="utf-8")
subprocess.run(["taskkill", "/PID", str(first.pid)], check=True)  # as clicking on the X
until("closed", lambda: first.poll() is not None)
if first.returncode or answers():
    sys.exit(f"FAIL  closing it: {first.returncode}")

install()
if json.loads(report.read_text(encoding="utf-8"))["regions"] != ["porto_alegre.yaml"]:
    sys.exit("FAIL  regions")
subprocess.run([PROGRAM / "unins000.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True)
until("removed", lambda: not WINDOW.exists())
if not search.is_file():
    sys.exit("FAIL  the person's searches were removed")
print("ok    the person's searches stay")
