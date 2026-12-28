"""The map step (stage 8): Apps Script code for a map inside the spreadsheet.

`house-hunter map` writes two files into ``data_dir/map``: Code.gs and
Page.html, to paste into the spreadsheet's Apps Script project (Extensions >
Apps Script). The script reads the House Hunter tab by column names, so new
properties and your own columns show up without generating the code again;
generate it again only after changing the tab, the language or the places.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from househunter.config import Config
from househunter.sheet import OFFLINE, YES_NO, column_names

PLACEHOLDER = "/*HOUSE_HUNTER_CONFIG*/ {}"
# Columns the map reads (ids of sheet.COLUMNS).
MAP_COLUMNS = (
    "id",
    "position",
    "score",
    "passes",
    "tier",
    "neighborhood",
    "address",
    "price",
    "total",
    "transit",
    "to_confirm",
    "failures",
    "link",
    "listing_status",
    "lat",
    "lon",
)
TEXT = {
    "en": {
        "menu": "House Hunter",
        "open": "Open the map",
        "title": "House Hunter map",
        "noTab": "Tab not found:",
        "noCoordinates": (
            "The tab has no Latitude/Longitude columns: run house-hunter sheet again."
        ),
        "address": "Address",
        "neighborhood": "Neighborhood",
        "price": "Rent / price",
        "total": "Monthly total",
        "transit": "Direct line",
        "failures": "Fails",
        "toConfirm": "To confirm",
        "openListing": "Open the listing",
        "showFailing": "Show properties that fail the filters",
        "showOffline": "Show listings that went offline",
        "shown": "shown",
    },
    "pt-BR": {
        "menu": "Caçador de Casas",
        "open": "Abrir o mapa",
        "title": "Mapa do Caçador de Casas",
        "noTab": "Aba não encontrada:",
        "noCoordinates": (
            "A aba não tem as colunas Latitude/Longitude: rode house-hunter sheet de novo."
        ),
        "address": "Endereço",
        "neighborhood": "Bairro",
        "price": "Aluguel / preço",
        "total": "Total mensal",
        "transit": "Linha direta",
        "failures": "Reprovado por",
        "toConfirm": "A confirmar",
        "openListing": "Abrir o anúncio",
        "showFailing": "Mostrar imóveis reprovados nos filtros",
        "showOffline": "Mostrar anúncios que saíram do ar",
        "shown": "na lista",
    },
}


def map_config(cfg: Config) -> dict:
    lang = cfg.output.language
    names = column_names(lang)
    text = dict(TEXT[lang])
    text.update(
        # Values in both languages: a sheet written before a language change
        # still reads right.
        yes=[YES_NO[x][0] for x in YES_NO],
        offline=[OFFLINE[x] for x in OFFLINE],
        tiers=[tier.label for tier in cfg.tiers],
    )
    every = sorted({name for x in ("en", "pt-BR") for name in column_names(x).values()})
    return {
        "tab": cfg.output.tab,
        "columns": {cid: names[cid] for cid in MAP_COLUMNS},
        # Every House Hunter column name, so none is shown as a person's note.
        "managed": every,
        "places": [{"name": p.name, "lat": p.lat, "lon": p.lon} for p in cfg.places],
        "text": text,
    }


def menu_name(cfg: Config) -> str:
    """The spreadsheet menu that opens the map."""
    return TEXT[cfg.output.language]["menu"]


def render(cfg: Config) -> tuple[str, str]:
    """(Code.gs, Page.html) for this configuration."""
    templates = resources.files("househunter") / "templates"
    code = (templates / "map_code.gs").read_text(encoding="utf-8")
    page = (templates / "map_page.html").read_text(encoding="utf-8")
    if code.count(PLACEHOLDER) != 1:
        raise RuntimeError("the map template has lost its configuration placeholder")
    # JSON is valid JavaScript; "</" is escaped so no value can close a tag.
    config = json.dumps(map_config(cfg), ensure_ascii=False, indent=2).replace("</", "<\\/")
    return code.replace(PLACEHOLDER, config), page


@dataclass(frozen=True)
class MapOutcome:
    folder: Path

    def message(self) -> str:
        return (
            f"map code written to {self.folder}/Code.gs and {self.folder}/Page.html.\n"
            "In the spreadsheet: Extensions > Apps Script; paste Code.gs, add an HTML file "
            "named Page with Page.html, save, run onOpen once and authorize it (only you "
            "can). The menu then opens the map."
        )


def run_map(cfg: Config, *, report: Callable[[str], None] = print) -> MapOutcome:
    code, page = render(cfg)
    folder = cfg.data_dir / "map"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Code.gs").write_text(code, encoding="utf-8")
    (folder / "Page.html").write_text(page, encoding="utf-8")
    outcome = MapOutcome(folder)
    report(outcome.message())
    return outcome
