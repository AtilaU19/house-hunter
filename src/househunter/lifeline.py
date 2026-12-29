"""A run started by the page ends with the program that started it.

The program holds one end of a pipe, the run's standard input, and never writes to it.
When that end closes, because the person stopped the run or because the program is gone
(even killed), the run is interrupted as Ctrl+C would. It works the same on Windows,
where one process cannot send Ctrl+C to another that has no console.
"""

from __future__ import annotations

import os
import signal
import threading

LIFELINE_ENV = "HOUSE_HUNTER_LIFELINE"


def hold(fd: int = 0) -> None:
    """Interrupt the main thread when the other end of the pipe closes."""

    def wait() -> None:
        try:
            # Not sys.stdin: its lock, held by this thread, would break the normal exit.
            while os.read(fd, 1):
                pass
        except OSError:
            pass
        # Both reach the main thread at once, even in the middle of a pause.
        if os.name == "nt":
            signal.raise_signal(signal.SIGINT)
        else:
            os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=wait, daemon=True).start()
