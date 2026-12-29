"""Command line entry point.

Each pipeline step is its own subcommand so it can run on its own. Steps that are
not built yet are listed with the plan stage that delivers them.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from househunter import __version__
from househunter.app import DEFAULT_PORT, run_app
from househunter.cities import REQUESTS_PER_SITE, find_sources
from househunter.collect import run_collection
from househunter.config import Config, ConfigError, load_config
from househunter.dedup_step import run_dedup
from househunter.http import FetchError, PoliteClient
from househunter.importer import run_import
from househunter.layers import LayerError
from househunter.lifeline import LIFELINE_ENV, hold
from househunter.mapcode import run_map
from househunter.places import run_flood, run_locate
from househunter.price_step import run_prices
from househunter.rank import run_score
from househunter.read import run_read
from househunter.regions import RegionError, run_region
from househunter.sheet import SheetError, run_sheet
from househunter.state import StateError, StateStore
from househunter.transit_step import run_transit
from househunter.wizard import TEXTS, WizardError, run_wizard
from househunter.xlsx import XlsxError

DEFAULT_CONFIG = Path("config/local.yaml")
DEFAULT_LAYERS = Path("data/layers")

# step name -> (help text, plan stage that implements it)
PLANNED_STEPS = {}


def _summary(cfg: Config) -> str:
    f = cfg.filters
    budget = (
        f"max monthly total {f.max_monthly_total:,.0f}"
        if cfg.mode == "rent"
        else f"max price {f.max_price:,.0f}"
    )
    tiers = ", ".join(
        t.label
        + (
            f" ({len(t.neighborhoods)} neighborhoods)"
            if t.neighborhoods
            else f" (within {t.max_km:g} km of {t.near_place})"
            if t.near_place
            else " (everything else)"
        )
        for t in cfg.tiers
    )
    flood = (
        ", ".join(
            f"{k} >= {v.min_distance_m:g} m" + ("" if v.required else " (score only)")
            for k, v in cfg.flood_maps.items()
        )
        if cfg.flood_enabled
        else "disabled"
    )
    others = [k for k in cfg.region.flood_layers if k not in cfg.flood_maps]
    if others:
        flood += f"; other maps of the region: {', '.join(others)}"
    return "\n".join(
        [
            f"Configuration OK: {cfg.path}",
            f"  search:   {cfg.name} ({cfg.mode}) in {cfg.region.name}",
            f"  filters:  {budget}; >= {f.min_bedrooms} bedrooms; "
            f"types {', '.join(f.property_types)}",
            f"  places:   {', '.join(p.name for p in cfg.places) or 'none'}",
            f"  tiers:    {tiers}",
            f"  flood:    {flood}",
            f"  sources:  {', '.join(cfg.sources)} (pause {cfg.http.delay_seconds:g} s per site)",
            f"  sheet:    {'configured' if cfg.output.google_sheet_id else 'not set (xlsx only)'}",
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="house-hunter", description="Find, deduplicate and score real estate listings."
    )
    parser.add_argument("--version", action="version", version=f"House Hunter {__version__}")
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"search configuration file (default: {DEFAULT_CONFIG})",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    page = sub.add_parser(
        "app",
        help="open House Hunter in your browser: criteria, runs, results and map in one page "
        "(only this computer can reach it)",
    )
    page.add_argument("--language", choices=sorted(TEXTS), default="pt-BR", help="default: pt-BR")
    page.add_argument("--port", type=int, help=f"default: {DEFAULT_PORT}, or a free one")
    page.add_argument(
        "--no-browser", action="store_true", help="only print the address, do not open it"
    )
    init = sub.add_parser(
        "init",
        help="ask the search's questions and write the configuration file (never overwrites)",
    )
    init.add_argument("--language", choices=sorted(TEXTS), default="pt-BR", help="default: pt-BR")
    region = sub.add_parser(
        "region",
        help="write the region file of a Brazilian city from public IBGE data (never overwrites)",
    )
    region.add_argument("place", metavar="'City, UF'", help="for example 'Canoas, RS'")
    sub.add_parser("check-config", help="validate the configuration and print a summary")
    status = sub.add_parser("status", help="show recent runs and what changed in each")
    status.add_argument("--runs", type=int, default=10, help="how many runs to show (default 10)")
    read = sub.add_parser("read", help="read the page of each new or outdated listing")
    read.add_argument(
        "--source", action="append", metavar="SITE", help="read only this site (repeatable)"
    )
    sub.add_parser("dedup", help="find which listings are the same property")
    sub.add_parser("locate", help="place each listing in its official neighborhood")
    sub.add_parser("score", help="apply the filters, score and rank each property")
    sub.add_parser("sheet", help="write the ranking to the .xlsx file and the Google Sheet")
    sub.add_parser("map", help="write the Apps Script code of the map inside the spreadsheet")
    every = sub.add_parser(
        "all",
        help="run every step in order: collect, locate, flood, prices, transit, read, locate, "
        "flood, transit, dedup, score, sheet (what comes before read lets it skip listings that "
        "cannot pass and spend its requests on the best ones; the second locate, flood and "
        "transit place the listings whose coordinates came from their page)",
    )
    every.add_argument(
        "--skip-sites",
        action="store_true",
        help="work on the listings already stored: no collect and no read (after changing the "
        "search file)",
    )
    sub.add_parser("flood", help="measure each listing's distance to the flood layers")
    sub.add_parser(
        "prices",
        help="reference R$/m² per neighborhood from real sales (buy, source sales); "
        "downloads the sales files when missing or older than 30 days",
    )
    sub.add_parser(
        "transit",
        help="direct line from each listing to the places with max_walk_to_stop_m; "
        "downloads the region's GTFS file when missing or older than 30 days",
    )
    collect = sub.add_parser("collect", help="collect listings from each configured site")
    collect.add_argument(
        "--source",
        action="append",
        metavar="SITE",
        help="collect only from this site (repeat for more); default: every configured site",
    )
    imported = sub.add_parser(
        "import", help="import listing pages you saved from a site that refuses scripts"
    )
    imported.add_argument(
        "paths", nargs="+", type=Path, metavar="PATH", help="saved .html pages or folders of them"
    )
    for name, (text, stage) in PLANNED_STEPS.items():
        sub.add_parser(name, help=f"{text} [planned, stage {stage}]")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.pop(LIFELINE_ENV, None):
        hold()
    if args.command in PLANNED_STEPS:
        _, stage = PLANNED_STEPS[args.command]
        print(
            f"'{args.command}' is not implemented yet (planned for stage {stage}).", file=sys.stderr
        )
        return 2
    if args.command == "init":
        try:
            run_wizard(args.config, args.config.parent / "regions", language=args.language)
        except (WizardError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if args.command == "app":
        folder = args.config.parent
        if not (folder / "regions").is_dir():
            print(
                f"{folder}/regions not found: run it from the House Hunter folder.", file=sys.stderr
            )
            return 1
        try:
            run_app(
                folder, language=args.language, port=args.port, open_browser=not args.no_browser
            )
        except (OSError, OverflowError) as exc:
            print(f"Cannot open the page: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "region":
        return _region(args.place, args.config.parent / "regions")
    if not args.config.exists() and args.config == DEFAULT_CONFIG:
        print(
            f"{DEFAULT_CONFIG} not found. Run house-hunter init to answer a few questions, or "
            f"copy config/example.yaml to {DEFAULT_CONFIG} and edit it, or pass --config.",
            file=sys.stderr,
        )
        return 1
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.command == "status":
        return _status(cfg, args.runs)
    if args.command == "collect":
        return _collect(cfg, args.source)
    if args.command == "read":
        return _read(cfg, args.source)
    if args.command == "import":
        return _import(cfg, args.paths)
    if args.command in ("locate", "flood", "prices", "transit"):
        step = {
            "locate": run_locate,
            "flood": run_flood,
            "prices": run_prices,
            "transit": run_transit,
        }[args.command]
        try:
            step(cfg)
        except (ValueError, LayerError, FetchError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 1
        except (StateError, sqlite3.Error) as exc:
            print(f"Cannot use the state database: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "map":
        try:
            run_map(cfg)
        except OSError as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if args.command in ("sheet", "all"):
        # The first locate and flood come before read so that read can skip the
        # listings a filter rules out (flooded, outside the neighborhoods) and
        # spend its requests on the best ones. The second pair places the
        # listings whose coordinates came from their page. Dedup needs no
        # earlier run: score handles listings that are not grouped yet.
        if args.command == "sheet":
            steps = [("sheet", run_sheet)]
        else:
            place = [("locate", run_locate), ("flood", run_flood)]
            prices, transit = ("prices", run_prices), ("transit", run_transit)
            rank = [("dedup", run_dedup), ("score", run_score), ("sheet", run_sheet)]
            if args.skip_sites:
                steps = [*place, prices, transit, *rank]
            else:
                sites = [("collect", run_collection), *place, prices, transit, ("read", run_read)]
                steps = [*sites, *place, transit, *rank]
        try:
            for number, (name, step) in enumerate(steps, 1):
                if len(steps) > 1:
                    print(f"[{number}/{len(steps)}] {name}", flush=True)
                step(cfg)
        except (ValueError, LayerError, FetchError, SheetError, XlsxError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 1
        except (StateError, sqlite3.Error) as exc:
            print(f"Cannot use the state database: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "score":
        try:
            run_score(cfg)
        except (StateError, sqlite3.Error) as exc:
            print(f"Cannot use the state database: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "dedup":
        try:
            run_dedup(cfg)
        except (StateError, sqlite3.Error) as exc:
            print(f"Cannot use the state database: {exc}", file=sys.stderr)
            return 1
        return 0
    print(_summary(cfg))
    return 0


def _region(place: str, regions_dir: Path) -> int:
    def site_client() -> PoliteClient:
        return PoliteClient(delay_seconds=5, max_requests_per_host=REQUESTS_PER_SITE)

    try:
        run_region(
            place,
            regions_dir,
            DEFAULT_LAYERS,
            client=PoliteClient(delay_seconds=2, max_requests_per_host=50),
            find_sources=lambda city, uf: find_sources(city, uf, new_client=site_client),
        )
    except (RegionError, FetchError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def _collect(cfg: Config, sources: list[str] | None) -> int:
    try:
        outcomes = run_collection(cfg, sources=sources)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (StateError, sqlite3.Error) as exc:
        print(f"Cannot use the state database: {exc}", file=sys.stderr)
        return 1
    # Exit 0 even for partial runs: they are recorded, and `status` shows why.
    # Exit 1 when no configured site has a collector: nothing was collected.
    return 0 if any(o.summary is not None for o in outcomes) else 1


def _read(cfg: Config, sources: list[str] | None) -> int:
    try:
        outcomes = run_read(cfg, sources=sources)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (StateError, sqlite3.Error) as exc:
        print(f"Cannot use the state database: {exc}", file=sys.stderr)
        return 1
    return 0 if any(o.stopped != "no reader for this site yet" for o in outcomes) else 1


def _import(cfg: Config, paths: list[Path]) -> int:
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        print(f"not found: {', '.join(missing)}", file=sys.stderr)
        return 1
    try:
        outcome = run_import(cfg, paths)
    except (StateError, sqlite3.Error) as exc:
        print(f"Cannot use the state database: {exc}", file=sys.stderr)
        return 1
    return 0 if outcome.imported else 1


def _status(cfg: Config, limit: int) -> int:
    path = cfg.data_dir / "state.sqlite"
    if not path.exists():
        print(f"No state yet ({path} does not exist). Run a collection first.")
        return 0
    try:
        with StateStore(path) as store:
            active, gone = store.count("active"), store.count("gone")
            runs = store.runs(max(limit, 1))
    except (StateError, sqlite3.Error) as exc:
        print(f"Cannot read the state database: {exc}", file=sys.stderr)
        return 1
    print(f"State: {path}  ({active} active listings, {gone} gone)")
    for run in runs:
        if run.finished_at is None:
            outcome = "running or interrupted"
        else:
            outcome = "complete" if run.complete else f"partial ({run.note or 'stopped early'})"
        c = run.counts
        changes = (
            f"new {c.get('new', 0)}, price {c.get('price_changed', 0)}, "
            f"other {c.get('changed', 0)}, back {c.get('reappeared', 0)}, "
            f"same {c.get('unchanged', 0)}, gone {c.get('gone', 0)}"
            if c
            else "no counts"
        )
        print(f"  #{run.run_id} {run.started_at} {run.source}: {outcome}; {changes}")
    return 0
