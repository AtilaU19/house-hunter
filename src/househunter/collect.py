"""The collection step: run each site's collector and record what it saw.

Every listing read is recorded in the state database, in a run of its site. A
run is complete only when the collector says so (it read every result the site
reports); a partial run marks nothing as gone. A site without a collector, or
one that blocks, never stops the other sites.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from househunter.collectors import CollectorError, CollectResult, Search, collector_for
from househunter.config import Config
from househunter.http import PoliteClient, client_from_config
from househunter.read import within_region
from househunter.state import RunSummary, StateStore


@dataclass(frozen=True)
class SourceOutcome:
    source: str
    summary: RunSummary | None  # None when the site has no collector
    message: str


def run_collection(
    cfg: Config,
    *,
    sources: list[str] | None = None,
    client: PoliteClient | None = None,
    store: StateStore | None = None,
    report: Callable[[str], None] = print,
) -> list[SourceOutcome]:
    chosen = list(dict.fromkeys(sources or cfg.sources))  # each site once
    unknown = [s for s in chosen if s not in cfg.sources]
    if unknown:
        raise ValueError(f"not in the configuration's sources: {', '.join(unknown)}")
    client = client or client_from_config(cfg)
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    outcomes = []
    try:
        store.claim_mode(cfg.mode)
        for source in chosen:
            try:
                collector = collector_for(source, cfg.region.source_settings.get(source, {}))
            except CollectorError as exc:
                message = f"{source}: {exc}; skipped"
                report(message)
                outcomes.append(SourceOutcome(source, None, message))
                continue
            if collector is None:
                message = f"{source}: no collector yet, skipped"
                report(message)
                outcomes.append(SourceOutcome(source, None, message))
                continue
            report(f"{source}: collecting...")
            try:
                result = collector.collect(client, Search.from_config(cfg, source))
            except Exception as exc:  # noqa: BLE001 - one site must not stop the others
                result = CollectResult(note=f"collector failed: {type(exc).__name__}: {exc}")
            run_id = store.start_run(source)
            for listing in result.listings:
                store.record(run_id, within_region(listing, cfg.region.bbox))
            summary = store.finish_run(run_id, complete=result.complete, note=result.note)
            c = summary.counts
            message = (
                f"{source}: {len(result.listings)} listings "
                f"({'complete' if summary.complete else 'partial: ' + (summary.note or '?')}); "
                f"new {c.get('new', 0)}, price {c.get('price_changed', 0)}, "
                f"back {c.get('reappeared', 0)}, gone {c.get('gone', 0)}"
            )
            report(message)
            outcomes.append(SourceOutcome(source, summary, message))
    finally:
        if own_store:
            store.close()
    return outcomes
