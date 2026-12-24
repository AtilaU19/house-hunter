"""Command line entry point.

Each pipeline step is its own subcommand so it can run on its own. Steps that are
not built yet are listed with the plan stage that delivers them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from househunter import __version__
from househunter.config import Config, ConfigError, load_config

DEFAULT_CONFIG = Path("config/local.yaml")

# step name -> (help text, plan stage that implements it)
PLANNED_STEPS = {
    "collect": ("collect listings from each configured site", 2),
    "read": ("read each listing page into structured fields", 3),
    "dedup": ("merge listings of the same property", 4),
    "locate": ("geocode and assign the official neighborhood", 5),
    "flood": ("measure distances to the region's flood layers", 5),
    "places": ("compute access to the configured places", 6),
    "score": ("apply filters and compute the score", 6),
    "sheet": ("update the Google Sheet (or write the .xlsx file)", 7),
    "map": ("build the Apps Script map code", 8),
    "all": ("run every step in order", 7),
}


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
        ", ".join(f"{k} >= {v:g} m" for k, v in cfg.flood_min_distance_m.items())
        if cfg.flood_enabled
        else "disabled"
    )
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
    sub.add_parser("check-config", help="validate the configuration and print a summary")
    for name, (text, stage) in PLANNED_STEPS.items():
        sub.add_parser(name, help=f"{text} [planned, stage {stage}]")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in PLANNED_STEPS:
        _, stage = PLANNED_STEPS[args.command]
        print(
            f"'{args.command}' is not implemented yet (planned for stage {stage}).", file=sys.stderr
        )
        return 2
    if not args.config.exists() and args.config == DEFAULT_CONFIG:
        print(
            f"{DEFAULT_CONFIG} not found. Copy config/example.yaml to {DEFAULT_CONFIG} "
            "and edit it, or pass --config.",
            file=sys.stderr,
        )
        return 1
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(_summary(cfg))
    return 0
