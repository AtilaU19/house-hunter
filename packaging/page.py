"""Uses the page inside the window of the installed program, for the try_*.py scripts:
the window is opened with OPEN in its environment. Needs websocket-client."""

import json
import time
import urllib.request

import websocket

PORT = 9333
OPEN = {"QTWEBENGINE_REMOTE_DEBUGGING": f"127.0.0.1:{PORT}"}
DRAWN = "document.querySelector('main').innerText.startsWith('Que imóvel você procura?')"
LINK = """(() => { const a = document.createElement('a');
  a.href = 'https://a.example/'; a.target = '_blank'; document.body.append(a); a.click(); })()"""
FILE = """(() => { const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['ok'])); a.download = 'house-hunter-test.xlsx';
  a.click(); })()"""


def run(script: str):
    """The value of a script in the page, or None while there is no page."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=3) as answer:
            page = next(p for p in json.load(answer) if p["type"] == "page")
        link = websocket.create_connection(
            page["webSocketDebuggerUrl"], timeout=5, suppress_origin=True
        )
        try:
            order = {"expression": script, "userGesture": True, "returnByValue": True}
            link.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": order}))
            end = time.monotonic() + 5
            while time.monotonic() < end:
                if (reply := json.loads(link.recv())).get("id") == 1:
                    return reply["result"]["result"].get("value")
        finally:
            link.close()
    except (OSError, ValueError, StopIteration, websocket.WebSocketException):
        pass
    return None
