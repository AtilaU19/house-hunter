"""house-hunter.exe: the commands, which the program runs for each search."""

import sys

# A packaged Python ignores PYTHONUTF8 and PYTHONUNBUFFERED.
for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

from househunter.cli import main  # noqa: E402

raise SystemExit(main())
