"""The prices step: the reference R$/m² of each neighborhood from real sales.

With ``price_reference.source`` set to ``listings`` (the default) nothing is
needed: the references come from the active listings in the state. With
``sales`` (buy searches only), each file of the region's ``sales_data`` is
downloaded once into the layers folder and read, and the references replace the
stored ones as a whole.

The city publishes these files monthly. A copy older than ``REFRESH_DAYS`` is
downloaded again to a temporary name, checked, and then replaces the old copy.
If that fails the old copy is kept and the report says so: a good file is never
deleted.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from househunter.config import Config
from househunter.http import FetchError, PoliteClient, client_from_config
from househunter.layers import LayerError
from househunter.places import ensure, layers_dir, name_key
from househunter.sales import SalesError, SalesRule, references
from househunter.state import StateStore

REFRESH_DAYS = 30
# The temporary copy keeps the file's extension: the check reads it by extension.
TEMP_TAG = ".new"


@dataclass(frozen=True)
class PricesOutcome:
    source: str
    files: int
    downloaded: int
    refreshed: int
    kept: int  # a refresh failed: the previous copy is still used
    neighborhoods: int

    def message(self) -> str:
        if self.source == "listings":
            return "price references come from the listings: nothing to download"
        return (
            f"{self.neighborhoods} neighborhoods with a sales reference from {self.files} files "
            f"({self.downloaded} downloaded, {self.refreshed} refreshed, "
            f"{self.kept} kept as they were)"
        )


def local_file(cfg: Config, url: str) -> Path:
    """<region id>-sales-<last part of the URL path>, in the layers folder."""
    return layers_dir(cfg) / f"{cfg.region.id}-sales-{urlsplit(url).path.rsplit('/', 1)[-1]}"


def _wanted(cfg: Config) -> tuple[str, ...]:
    """The neighborhoods the search names, in order and without repeats."""
    return tuple(dict.fromkeys(name for tier in cfg.tiers for name in tier.neighborhoods))


def _rule(cfg: Config) -> SalesRule:
    p = cfg.price_reference
    return SalesRule(
        months=p.months,
        min_area_m2=p.min_area_m2,
        max_area_m2=p.max_area_m2,
        max_year_built=p.max_year_built,
        min_samples=p.min_samples,
    )


def _checker(cfg: Config, today: date) -> Callable[[Path], object]:
    """Reads the whole file with the region's format: a file that cannot be read is refused."""
    fmt = cfg.region.sales.format  # type: ignore[union-attr]  # checked by the caller
    rule = _rule(cfg)

    def check(path: Path) -> None:
        try:
            references([path], fmt, rule, today)
        except SalesError as exc:
            raise LayerError(str(exc)) from exc

    return check


def _age_days(path: Path, today: date) -> int:
    return (today - datetime.fromtimestamp(path.stat().st_mtime).date()).days


def _fetch(
    url: str,
    target: Path,
    client: PoliteClient,
    report: Callable[[str], None],
    check: Callable[[Path], object],
    today: date,
) -> str:
    """'downloaded', 'refreshed', 'current' or 'kept'. Raises when a new file fails."""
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


def run_prices(
    cfg: Config,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
    today: date | None = None,
) -> PricesOutcome:
    if cfg.price_reference.source != "sales":
        outcome = PricesOutcome("listings", 0, 0, 0, 0, 0)
        report(outcome.message())
        return outcome
    sales = cfg.region.sales
    if sales is None:  # the configuration refuses this combination; kept for safety
        raise LayerError(f"region {cfg.region.id} has no sales_data")
    today = today or date.today()
    client = client or client_from_config(cfg)
    check = _checker(cfg, today)
    layers_dir(cfg).mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    counts = {"downloaded": 0, "refreshed": 0, "kept": 0, "current": 0}
    for url in sales.files:
        target = local_file(cfg, url)
        counts[_fetch(url, target, client, report, check, today)] += 1
        paths.append(target)
    try:
        refs = references(paths, sales.format, _rule(cfg), today)
    except SalesError as exc:
        raise LayerError(
            f"{exc} (delete that file in {layers_dir(cfg)} to download it again)"
        ) from exc
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    try:
        store.claim_mode(cfg.mode)
        store.replace_price_references(
            [
                {
                    "neighborhood_key": key,
                    "name": ref.neighborhood,
                    "price_per_m2": ref.price_per_m2,
                    "samples": ref.samples,
                    "low": ref.low,
                    "high": ref.high,
                }
                for key, ref in refs.items()
            ]
        )
    finally:
        if own_store:
            store.close()
    missing = [name for name in _wanted(cfg) if name_key(name) not in refs]
    if missing:
        report(
            f"no sales reference for {', '.join(missing)}: fewer than "
            f"{cfg.price_reference.min_samples} comparable sales, or the file writes the name "
            "another way (region sales_data.format.names); the discount there is to confirm"
        )
    outcome = PricesOutcome(
        source="sales",
        files=len(paths),
        downloaded=counts["downloaded"],
        refreshed=counts["refreshed"],
        kept=counts["kept"],
        neighborhoods=len(refs),
    )
    report(outcome.message())
    return outcome
