"""Uses dist/House-Hunter-x86_64.AppImage as a person would, on a screen of its own
(xvfb-run) and in a home of its own: opens it, opens it twice, adds it to the menu and
closes it. Needs xdotool and pillow."""

import http.client
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import ImageGrab

FILE = Path("dist/House-Hunter-x86_64.AppImage").absolute()
SHOTS = Path("dist/shots").absolute()
HOME = Path(tempfile.mkdtemp())
PERSON = HOME / ".local/share/house-hunter"
opened = HOME / "opened"
# In the place of a browser: says how it was called.
browser = HOME / "browser"
browser.write_text(f'#!/bin/sh\necho "$1 [$LD_LIBRARY_PATH]" >> "{opened}"\n')
browser.chmod(0o755)
env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
env |= {"HOME": str(HOME), "BROWSER": str(browser), "LD_LIBRARY_PATH": "/before"}


def until(what, test, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            print(f"ok    {what}", flush=True)
            return
        time.sleep(0.3)
    picture("failed")
    log = PERSON / "house-hunter.log"
    print(log.read_text() if log.exists() else "no log")
    sys.exit(f"FAIL  {what}")


def answers():
    try:
        port = int((PERSON / "port").read_text())
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        link.request("GET", "/")
        return link.getresponse().status == 200
    except (OSError, ValueError):
        return False


def tool(*words):
    return subprocess.run(["xdotool", *words], capture_output=True, text=True).stdout


def window():
    found = tool("search", "--onlyvisible", "--name", "^House Hunter$").split()
    if not found:
        return None
    lines = tool("getwindowgeometry", "--shell", found[-1]).split()
    return {k: int(v) for k, v in (line.split("=") for line in lines)}


def click_from_bottom(pixels):
    at = window()
    x, y = at["X"] + at["WIDTH"] // 2, at["Y"] + at["HEIGHT"] - pixels
    tool("mousemove", str(x), str(y), "click", "1")


def picture(name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(SHOTS / f"{name}.png")


first = subprocess.Popen([FILE], env=env, stderr=subprocess.DEVNULL)
until("the page answers", answers)
until("the window shows", window)
until("the browser was opened", opened.exists)
page = opened.read_text()
if "http://127.0.0.1:" not in page or not page.strip().endswith("[/before]"):
    sys.exit(f"FAIL  the browser got the libraries of the program: {page.split('[')[-1]}")
time.sleep(1)
picture("window")
if subprocess.run([FILE], env=env, stderr=subprocess.DEVNULL, timeout=40).returncode:
    sys.exit("FAIL  opening it twice")
until("opening it twice shows the first one", lambda: opened.read_text().count("http") == 2)

entry = HOME / ".local/share/applications/house-hunter.desktop"
click_from_bottom(45)
until("added to the menu", entry.exists)
if f'Exec="{FILE}"' not in entry.read_text():
    sys.exit(f"FAIL  {entry.read_text()}")
time.sleep(0.5)
picture("menu")

click_from_bottom(95)
until("closed", lambda: first.poll() is not None)
if first.returncode or answers():
    sys.exit(f"FAIL  closing it: {first.returncode}")
print((PERSON / "house-hunter.log").read_text())
