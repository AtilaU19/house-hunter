"""The sheet step (stage 7): the ranking as a spreadsheet.

One row per property, matched to the existing rows by the ID column. House
Hunter writes only its own columns; every other column (Status, visit notes,
anything a person adds) is kept as it is, attached to its row. A property no
longer in the results keeps its row, marked as offline. A tab that already has
data but no ID column was not written by House Hunter and is refused.

The .xlsx file is always written; the Google Sheet only when
``output.google_sheet_id`` is set (needs the optional "sheets" dependencies and
a service account whose key file path is in the environment variable named by
``output.credentials_env``).
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from househunter.config import Config
from househunter.models import Listing
from househunter.read import current, measured
from househunter.state import StateStore
from househunter.table import TableError, column_index, merge
from househunter.xlsx import content_lost_on_rewrite, read_xlsx, sheet_names, write_xlsx

NOT_INFORMED = {"en": "N/I", "pt-BR": "N/I"}
YES_NO = {"en": ("Yes", "No"), "pt-BR": ("Sim", "Não")}
ACTIVE = {"en": "active", "pt-BR": "ativo"}
OFFLINE = {"en": "offline", "pt-BR": "fora do ar"}
# A row whose property was found to be the same as the one in another row.
REPEATED = {"en": "repeated", "pt-BR": "repetido"}
SAME_AS = {"en": "same property as", "pt-BR": "mesmo imóvel que"}

# Column ids and their names per language. Order = order of a new sheet.
COLUMNS: list[tuple[str, str, str]] = [
    ("id", "ID", "ID"),
    ("position", "Rank", "Posição"),
    ("score", "Score", "Nota"),
    ("passes", "Passes the filters", "Passa nos filtros"),
    ("tier", "Tier", "Faixa"),
    ("neighborhood", "Neighborhood (official)", "Bairro (oficial)"),
    # As the site wrote it, unchecked: shown only, never scored or filtered.
    ("neighborhood_listing", "Neighborhood (listing)", "Bairro (anúncio)"),
    ("address", "Address", "Endereço"),
    ("price", "Rent / price", "Aluguel / preço"),
    ("condo_fee", "Condo fee", "Condomínio"),
    ("property_tax", "Property tax (month)", "IPTU (mês)"),
    ("other_fees", "Other fees", "Taxas"),
    ("total", "Monthly total", "Total mensal"),
    ("area", "Area (m²)", "Área (m²)"),
    ("price_per_m2", "Price per m²", "Preço por m²"),
    ("reference_per_m2", "Reference per m²", "Referência por m²"),
    # Whole percent; negative means dearer than the reference.
    ("discount", "Discount (%)", "Desconto (%)"),
    ("bedrooms", "Bedrooms (site)", "Quartos (site)"),
    ("bedrooms_text", "Bedrooms (text)", "Dormitórios (texto)"),
    ("bathrooms", "Bathrooms", "Banheiros"),
    ("parking", "Parking", "Vagas"),
    ("floor", "Floor", "Andar"),
    ("elevator", "Elevator", "Elevador"),
    ("furnished", "Furnished", "Mobiliado"),
    ("pets", "Pets", "Aceita animais"),
    ("flood", "Flood distance (m)", "Distância da enchente (m)"),
    ("access", "Distance to places (km)", "Distância aos locais (km)"),
    ("transit", "Direct line to places", "Linha direta aos locais"),
    ("to_confirm", "To confirm", "A confirmar"),
    ("failures", "Fails", "Reprovado por"),
    ("link", "Link", "Link"),
    ("other_links", "Other listings", "Outros anúncios"),
    ("listing_status", "Listing status", "Situação do anúncio"),
    ("lat", "Latitude", "Latitude"),
    ("lon", "Longitude", "Longitude"),
]
LINK_COLUMNS = ("link",)

# The few English labels of the score, translated for the sheet.
_PT_LABELS = {
    "monthly total above budget": "total mensal acima do orçamento",
    "price above budget": "preço acima do orçamento",
    "condo fee above limit": "condomínio acima do limite",
    "too few bedrooms": "poucos quartos",
    "text states fewer bedrooms": "o texto diz menos dormitórios",
    "too few bathrooms": "poucos banheiros",
    "area below minimum": "área abaixo do mínimo",
    "property type": "tipo de imóvel",
    "no parking": "sem vaga",
    "excluded neighborhood": "bairro excluído",
    "rent": "aluguel",
    "price": "preço",
    "condo fee": "condomínio",
    "monthly total (fees not informed)": "total mensal (taxas não informadas)",
    "bedrooms": "quartos",
    "bedrooms (text does not confirm)": "dormitórios (o texto não confirma)",
    "bathrooms": "banheiros",
    "area": "área",
    "parking": "vaga",
    "neighborhood": "bairro",
    "neighborhood tier": "faixa do bairro",
    "flood distance": "distância da enchente",
    "price per m2": "preço por m²",
    "elevator or floor": "elevador ou andar",
    "price (parking not informed)": "preço (vaga não informada)",
    "listing text (not read)": "texto do anúncio (não lido)",
    "listing text (empty)": "texto do anúncio (vazio)",
    "condition": "estado",
    "neighborhood not listed": "bairro não listado",
    "discount below minimum": "desconto abaixo do mínimo",
    "area (bedrooms not informed)": "área (quartos não informados)",
    "discount (parking not informed)": "desconto (vaga não informada)",
    "condo fee (exception not confirmed)": "condomínio (exceção não confirmada)",
}


# Labels that end with the name of a place.
_PT_PLACE_LABELS = (
    ("too far from ", "longe demais de "),
    ("no direct line to ", "sem linha direta até "),
    ("direct line too slow to ", "linha direta demorada demais até "),
)


def column_names(language: str) -> dict[str, str]:
    return {cid: (en if language == "en" else pt) for cid, en, pt in COLUMNS}


def label(text: str, language: str) -> str:
    if language != "pt-BR":
        return text
    if text in _PT_LABELS:
        return _PT_LABELS[text]
    if text.startswith("near flood area ("):
        return "perto da enchente (" + text[len("near flood area (") :]
    for start, translated in _PT_PLACE_LABELS:
        if text.startswith(start):
            return translated + text[len(start) :]
    if text.startswith("access to "):
        rest = text[len("access to ") :].replace(
            " (transit not evaluated)", " (transporte não avaliado)"
        )
        return "acesso a " + rest
    return text


def _value(value: Any, language: str, digits: int = 2) -> Any:
    """A cell value: None stays "N/I", whole floats become ints, bools Yes/No."""
    if value is None:
        return NOT_INFORMED[language]
    if isinstance(value, bool):
        return YES_NO[language][0 if value else 1]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, float):
        return round(value, digits)
    return value


def line_text(line: dict[str, Any] | None, language: str) -> str:
    """ "T7, ~32 min (240 m to Stop A)": estimates, as the README says."""
    pt = language == "pt-BR"
    if line is None:
        return "sem linha direta" if pt else "no direct line"
    walk = f"{line['walk_m']} m {'até' if pt else 'to'} {line['stop']}"
    return f"{line['route']}, ~{line['total_min']} min ({walk})"


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)


def address(listing: Listing) -> str | None:
    parts = [p for p in (listing.street, listing.number) if p]
    return ", ".join(parts) or None


def _furnished(value: str | None, language: str) -> Any:
    if value is None:
        return None
    if language == "pt-BR":
        return {"yes": "Sim", "semi": "Semimobiliado", "no": "Não"}.get(value, value)
    return {"yes": "Yes", "semi": "Semi-furnished", "no": "No"}.get(value, value)


@dataclass(frozen=True)
class Property:
    """One property of the last score run with everything known about it."""

    entry: dict[str, Any]  # as stored by the score step (StateStore.results)
    listing: Listing  # its best listing, completed with the listing's page
    features: dict[str, Any]
    neighborhood: str | None  # official
    flood: dict[str, float | None]  # by map; None: farther than measured
    others: tuple[Listing, ...]  # the other listings of the same property


def properties(cfg: Config, store: StateStore) -> Iterator[Property]:
    """Every property of the last score run, in ranking order."""
    for entry in store.results():
        key = entry["key"]
        listing = store.get(key)
        if listing is None:
            continue
        details = store.details(key)
        here = current(listing, details, cfg.region.bbox)
        features = (details or {}).get("features") or {}
        location = store.location(key) or {}
        # Neighborhood and flood only when measured for the current coordinates.
        if not measured(here, location):
            location = {}
        flood = store.flood(key) if location else {}
        flood = {k: v for k, v in flood.items() if cfg.flood_enabled and k in cfg.flood_maps}
        others = (store.get(k) for k in entry["members"] if k != key)
        yield Property(
            entry,
            here,
            features,
            location.get("neighborhood"),
            flood,
            tuple(o for o in others if o is not None),
        )


def failures(entry: dict[str, Any], language: str) -> list[str]:
    """Why a property does not pass, in the language of the reader."""
    found = [label(t, language) for t in entry["result"]["failures"]]
    if entry["capped"]:
        found.append("limite por prédio" if language == "pt-BR" else "per-building limit")
    return found


def build_rows(cfg: Config, store: StateStore) -> list[dict[str, Any]]:
    """The managed cells of each property in the last score run, keyed by
    column id (see COLUMNS), values ready for the sheet."""
    lang = cfg.output.language
    rows = []
    for item in properties(cfg, store):
        entry, here, features, flood = item.entry, item.listing, item.features, item.flood
        result = entry["result"]
        price = here.rent if cfg.mode == "rent" else here.sale_price
        flood_text = (
            "; ".join(
                f"{layer}: {'> 20000' if d is None else round(d)}" for layer, d in flood.items()
            )
            if flood
            else None
        )
        access_text = "; ".join(
            f"{name}: {'?' if km is None else round(km, 1)}"
            for name, km in result.get("access_km", {}).items()
        )
        transit_text = "; ".join(
            f"{name}: {line_text(line, lang)}" for name, line in result.get("transit", {}).items()
        )
        values: dict[str, Any] = {
            "id": entry["group_id"],
            "position": entry["position"],
            "score": result["score"],
            "passes": result["passes"] and not entry["capped"],
            "tier": result["tier"],
            "neighborhood": item.neighborhood,
            "neighborhood_listing": (here.neighborhood or "").strip() or None,
            "address": address(here),
            "price": price,
            "condo_fee": here.condo_fee,
            "property_tax": here.property_tax,
            "other_fees": here.other_fees,
            "total": result["monthly_total"] if result["total_complete"] else None,
            "area": here.area_m2,
            "price_per_m2": result.get("price_per_m2"),
            "reference_per_m2": result.get("reference_per_m2"),
            "discount": _whole(result.get("discount")),
            "bedrooms": here.bedrooms,
            "bedrooms_text": features.get("bedrooms_stated"),
            "bathrooms": here.bathrooms,
            "parking": here.parking_spaces,
            "floor": features.get("floor"),
            "elevator": features.get("elevator"),
            "furnished": _furnished(features.get("furnished"), lang),
            "pets": features.get("pets"),
            "flood": flood_text,
            "access": access_text or None,
            "transit": transit_text or None,
            "to_confirm": "; ".join(label(t, lang) for t in result["to_confirm"]) or "",
            "failures": "; ".join(failures(entry, lang)),
            "link": here.url,
            "other_links": " ".join(o.url for o in item.others),
            "listing_status": ACTIVE[lang],
            # The coordinates used for the neighborhood and flood (for the map).
            "lat": here.lat,
            "lon": here.lon,
        }
        rows.append(
            {cid: _value(v, lang, 6 if cid in ("lat", "lon") else 2) for cid, v in values.items()}
        )
    return rows


def joined_ids(store: StateStore) -> dict[str, str]:
    """Listing -> ID of the property it is part of, when that is another listing.
    Such a listing may have had a row of its own before the duplicate was found."""
    return {
        member: entry["group_id"]
        for entry in store.results()
        for member in entry["members"]
        if member != entry["group_id"]
    }


def _repeated_rows(
    cfg: Config, existing: list[list], rows: list[dict[str, Any]], joined: dict[str, str]
) -> list[dict[str, Any]]:
    """What to write in the rows of the tab whose property is now in another row:
    no rank, not passing, and where the property is. The rest of the row stays."""
    lang = cfg.output.language
    at = column_index(existing[0], column_names(lang)["id"]) if existing else None
    if at is None:
        return []
    written = {str(row["id"]) for row in rows}
    in_tab = {str(row[at]).strip() for row in existing[1:] if at < len(row)}
    return [
        {
            "id": key,
            "position": _value(None, lang),
            "score": _value(None, lang),
            "passes": _value(False, lang),
            "failures": f"{SAME_AS[lang]} {joined[key]}",
            "listing_status": REPEATED[lang],
        }
        for key in sorted(in_tab - written)
        if joined.get(key) in written
    ]


def _as_named(rows: list[dict[str, Any]], names: dict[str, str]) -> list[dict[str, Any]]:
    return [{names[cid]: v for cid, v in row.items()} for row in rows]


def _translate_header(existing: list[list], language: str) -> list[list]:
    """Managed column names written in the other language are renamed to this
    one (changing output.language must not duplicate every column)."""
    if not existing:
        return existing
    names = column_names(language)
    other = {
        name: names[cid]
        for lang in ("en", "pt-BR")
        if lang != language
        for cid, name in column_names(lang).items()
    }
    header = list(existing[0])
    present = {str(h).strip() for h in header if h is not None}
    for i, cell in enumerate(header):
        target = other.get(str(cell).strip()) if isinstance(cell, str) else None
        if target and target not in present:
            header[i] = target
            present.add(target)
    return [header, *existing[1:]]


def merged_table(
    cfg: Config,
    existing: list[list],
    rows: list[dict[str, Any]],
    joined: dict[str, str] | None = None,
) -> list[list]:
    """The existing table updated with the rows; refuses a foreign tab.
    ``joined`` (see joined_ids) tells a repeated property from one offline."""
    names = column_names(cfg.output.language)
    existing = _translate_header(existing, cfg.output.language)
    if existing and any(cell not in (None, "") for row in existing for cell in row):
        if column_index(existing[0], names["id"]) is None:
            raise TableError(
                f"the tab '{cfg.output.tab}' has data but no '{names['id']}' column: it was "
                "not written by House Hunter, so it is left untouched (choose another "
                "output.tab)"
            )
    if not rows and any(cell not in (None, "") for row in existing[1:] for cell in row):
        raise SheetError(
            "there are no results to write (run score first): writing now would mark every "
            "row as offline"
        )
    return merge(
        existing,
        [names[c[0]] for c in COLUMNS],
        names["id"],
        _as_named(rows + _repeated_rows(cfg, existing, rows, joined or {}), names),
        gone_column=names["listing_status"],
        gone_value=OFFLINE[cfg.output.language],
    )


def write_xlsx_output(
    cfg: Config, rows: list[dict[str, Any]], joined: dict[str, str] | None = None
) -> Path:
    path = Path(cfg.output.xlsx_path)
    existing: list[list] = []
    if path.exists():
        # An unreadable file or tab stops the step: it is never replaced.
        if cfg.output.tab in sheet_names(path):
            existing = read_xlsx(path, cfg.output.tab)
        lost = content_lost_on_rewrite(path)
        if lost:
            raise SheetError(
                f"{path} has {', '.join(lost)}, which House Hunter cannot keep (it rewrites "
                "the file with values only). Move them to another file, keep your notes in "
                "the Google Sheet, or set output.xlsx_path to a new file."
            )
    table = merged_table(cfg, existing, rows, joined)
    link_index = {
        i
        for i, name in enumerate(table[0])
        if name in {column_names(cfg.output.language)[c] for c in LINK_COLUMNS}
    }
    sheets = _other_tabs(path, cfg.output.tab) if path.exists() else {}
    sheets[cfg.output.tab] = table
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        # Every version is kept: a backup is never overwritten.
        shutil.copy2(path, backup_path(path))
    write_xlsx(path, sheets, link_columns={cfg.output.tab: link_index})
    return path


def backup_path(path: Path) -> Path:
    """A new backup file next to the output: <name>.<date-time>[-n].xlsx."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.stem}.{stamp}{path.suffix}")
    n = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}.{stamp}-{n}{path.suffix}")
        n += 1
    return candidate


def _other_tabs(path: Path, tab: str) -> dict[str, list[list]]:
    """Other tabs of an existing workbook, kept as values (a person may have
    added tabs to the file)."""
    return {name: read_xlsx(path, name) for name in sheet_names(path) if name != tab}


# -- Google Sheets ------------------------------------------------------------------

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
TIMEOUT = 60  # seconds per Sheets API call


class SheetError(RuntimeError):
    """The Google Sheet could not be read or written."""


def google_session(cfg: Config) -> Any:
    """An authorized session for the Sheets API (service account)."""
    key_path = os.environ.get(cfg.output.credentials_env)
    if not key_path:
        raise SheetError(
            f"set the environment variable {cfg.output.credentials_env} to the path of the "
            "service account key file (never put the key in the repository)"
        )
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
    except ImportError:
        raise SheetError(
            'the Google Sheet needs the optional dependencies: pip install -e ".[sheets]"'
        ) from None
    credentials = service_account.Credentials.from_service_account_file(
        key_path, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    return AuthorizedSession(credentials)


def _check(response: Any, what: str) -> Any:
    if response.status_code >= 400:
        # Google's error message says why (e.g. the sheet is not shared with
        # the service account); it carries no credential.
        detail = ""
        try:
            detail = str(response.json().get("error", {}).get("message", ""))[:300]
        except (ValueError, AttributeError):
            pass
        raise SheetError(f"{what}: HTTP {response.status_code} {detail}".strip())
    return response.json() if response.content else {}


def _column_letter(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def write_google_sheet(
    cfg: Config, rows: list[dict[str, Any]], session: Any, joined: dict[str, str] | None = None
) -> int:
    """Read the tab, merge, write House Hunter's columns. Returns the number of
    rows of the tab."""
    sheet_id = cfg.output.google_sheet_id
    tab = cfg.output.tab
    base = f"{SHEETS_API}/{quote(str(sheet_id), safe='')}"
    meta = _check(
        session.get(f"{base}?fields=sheets.properties.title", timeout=TIMEOUT), "reading the sheet"
    )
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    target = f"'{tab.replace(chr(39), chr(39) * 2)}'"
    existing: list[list] = []
    if tab in titles:
        values = _check(
            session.get(f"{base}/values/{quote(target, safe='')}?valueRenderOption=FORMULA"),
            "reading the tab",
        )
        existing = values.get("values", [])
    table = merged_table(cfg, existing, rows, joined)
    if tab not in titles:
        _check(
            session.post(
                f"{base}:batchUpdate",
                json={"requests": [{"addSheet": {"properties": {"title": tab}}}]},
                timeout=TIMEOUT,
            ),
            "creating the tab",
        )
    # Only House Hunter's columns are sent, column by column, and only for rows
    # with an ID: a null value leaves the cell as it is (Sheets API), so a
    # person's cells, formulas and formatting are never sent back or retyped.
    names = column_names(cfg.output.language)
    managed = {names[c[0]] for c in COLUMNS}
    key_at = column_index(table[0], names["id"])
    data = []
    for col, name in enumerate(table[0]):
        if name not in managed:
            continue
        cells = [[name]]
        for row in table[1:]:
            keyed = key_at is not None and key_at < len(row) and row[key_at] not in (None, "")
            value = row[col] if keyed and col < len(row) else None
            cells.append([value])
        letter = _column_letter(col)
        data.append({"range": f"{target}!{letter}1:{letter}{len(table)}", "values": cells})
    _check(
        session.post(
            f"{base}/values:batchUpdate",
            json={"valueInputOption": "RAW", "data": data},
            timeout=TIMEOUT,
        ),
        "writing the tab",
    )
    return len(table) - 1


@dataclass(frozen=True)
class SheetOutcome:
    rows: int
    xlsx: Path
    google: bool

    def message(self) -> str:
        where = f"{self.xlsx}" + (" and the Google Sheet" if self.google else "")
        return f"{self.rows} properties written to {where}"


def run_sheet(
    cfg: Config,
    *,
    store: StateStore | None = None,
    session: Any = None,
    report: Callable[[str], None] = print,
) -> SheetOutcome:
    own_store = store is None
    store = store or StateStore(cfg.data_dir / "state.sqlite")
    try:
        store.claim_mode(cfg.mode)
        rows = build_rows(cfg, store)
        joined = joined_ids(store)
    finally:
        if own_store:
            store.close()
    xlsx = write_xlsx_output(cfg, rows, joined)
    google = False
    if cfg.output.google_sheet_id:
        try:
            write_google_sheet(cfg, rows, session or google_session(cfg), joined)
        except (SheetError, TableError):
            raise
        except Exception as exc:  # noqa: BLE001 - auth and transport errors of google-auth
            raise SheetError(f"Google Sheets: {type(exc).__name__}: {exc}") from exc
        google = True
    outcome = SheetOutcome(len(rows), xlsx, google)
    report(outcome.message())
    return outcome
