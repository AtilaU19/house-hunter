"""Public files that a city publishes again from time to time.

A file is downloaded when missing. A copy older than ``REFRESH_DAYS`` is
downloaded again to a temporary name, checked, and then replaces the old copy.
If that fails the old copy is kept and the report says so: a good file is never
deleted.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from househunter.http import FetchError, PoliteClient
from househunter.layers import LayerError
from househunter.places import ensure

REFRESH_DAYS = 30
# The temporary copy keeps the file's extension: a check may read it by extension.
TEMP_TAG = ".new"


def _age_days(path: Path, today: date) -> int:
    return (today - datetime.fromtimestamp(path.stat().st_mtime).date()).days


def fetch(
    url: str,
    target: Path,
    client: PoliteClient,
    report: Callable[[str], None],
    check: Callable[[Path], object],
    today: date,
) -> str:
    """'downloaded', 'refreshed', 'current' or 'kept'. Raises when a new file fails.
    ``check`` raises LayerError for a file that cannot be used."""
    if not target.exists():
        ensure(target, url, client, report, check)
        return "downloaded"
    if _age_days(target, today) <= REFRESH_DAYS:
        return "current"
    temp = target.with_name(f"{target.stem}{TEMP_TAG}{target.suffix}")
    try:
        report(f"refreshing {target.name} (older than {REFRESH_DAYS} days) ...")
        client.download(url, temp)
        check(temp)
    except (LayerError, FetchError, OSError) as exc:
        temp.unlink(missing_ok=True)
        report(f"refresh of {target.name} failed ({exc}); keeping the previous copy")
        return "kept"
    os.replace(temp, target)
    return "refreshed"
