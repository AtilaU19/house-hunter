"""Uses dist/House-Hunter-x86_64.AppImage as a person would, on a screen of its own
(xvfb-run) and in a home of its own: opens it, follows a link, saves a file, adds it to
the menu, opens it twice and closes it. Needs openbox, xdotool, pillow and websocket-client."""

import http.client
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import ImageGrab

sys.path.insert(0, str(Path(__file__).parents[1]))
import page  # noqa: E402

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
env |= {"HOME": str(HOME), "BROWSER": str(browser), "LD_LIBRARY_PATH": "/before"} | page.OPEN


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
    return found[-1] if found else None


def click_from_corner(right, bottom):
    shown = window()
    lines = tool("getwindowgeometry", "--shell", shown).split()
    size = dict(line.split("=") for line in lines)
    x, y = int(size["WIDTH"]) - right, int(size["HEIGHT"]) - bottom
    # In the window: the place on the screen that it gives counts the title twice.
    tool("mousemove", "--window", shown, str(x), str(y), "click", "1")


def picture(name):
    SHOTS.mkdir(parents=True, exist_ok=True)
    ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(SHOTS / f"{name}.png")


subprocess.Popen(["openbox"], stderr=subprocess.DEVNULL)  # it gives the windows the keyboard
first = subprocess.Popen([FILE], env=env, stderr=subprocess.DEVNULL)
until("the page answers", answers)
until("the window shows", window)
until("the page is drawn in the window", lambda: page.run(page.DRAWN))
time.sleep(1)
picture("window")
if opened.exists():
    sys.exit("FAIL  it opened a browser")

entry = HOME / ".local/share/applications/house-hunter.desktop"
click_from_corner(420, 23)
until("added to the menu", entry.exists)
if f'Exec="{FILE}"' not in entry.read_text():
    sys.exit(f"FAIL  {entry.read_text()}")

page.run(page.LINK)
until("a link opens the browser", opened.exists)
if opened.read_text() != "https://a.example/ [/before]\n":
    sys.exit(f"FAIL  the browser got the libraries of the program: {opened.read_text()}")
page.run(page.FILE)
saved = HOME / "Downloads/house-hunter-test.xlsx"
until("a file is saved", saved.exists)
time.sleep(0.5)
picture("saved")

again = {k: v for k, v in env.items() if k not in page.OPEN}
if subprocess.run([FILE], env=again, stderr=subprocess.DEVNULL, timeout=40).returncode:
    sys.exit("FAIL  opening it twice")
print("ok    opening it twice shows the first one")
if len(tool("search", "--onlyvisible", "--name", "^House Hunter$").split()) != 1:
    sys.exit("FAIL  there are two windows")

tool("key", "ctrl+q")
until("closed", lambda: first.poll() is not None)
if first.returncode or answers():
    sys.exit(f"FAIL  closing it: {first.returncode}")
print((PERSON / "house-hunter.log").read_text())
