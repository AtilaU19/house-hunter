"""Region files for any Brazilian municipality, from public IBGE data.

``run_region("Vale Exemplo, RS", regions_dir, layers_dir, client=client)`` writes
``regions_dir/vale_exemplo_rs.yaml``: the municipality's bounding box, its
official neighborhoods (Census 2022, when IBGE names them) and the listing sites
the caller chooses. Only IBGE is read, through the polite client. What IBGE does
not give (flood layers, sales data, transit) is left out and reported.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from househunter.config import load_region
from househunter.http import PoliteClient
from househunter.layers import LayerError
from househunter.places import name_key, neighborhoods_name, read_neighborhoods

UFS = (
    "AC",
    "AL",
    "AP",
    "AM",
    "BA",
    "CE",
    "DF",
    "ES",
    "GO",
    "MA",
    "MT",
    "MS",
    "MG",
    "PA",
    "PB",
    "PR",
    "PE",
    "PI",
    "RJ",
    "RN",
    "RS",
    "RO",
    "RR",
    "SC",
    "SP",
    "SE",
    "TO",
)
MUNICIPALITIES_URL = "https://servicodados.ibge.gov.br/api/v1/localidades/estados/{uf}/municipios"
METADATA_URL = "https://servicodados.ibge.gov.br/api/v3/malhas/municipios/{code}/metadados"
NEIGHBORHOODS_URL = (
    "https://geoftp.ibge.gov.br/organizacao_do_territorio/malhas_territoriais/"
    "malhas_de_setores_censitarios__divisoes_intramunicipais/censo_2022/bairros/shp/"
    "UF/{uf}_bairros_CD2022.zip"
)
# IBGE publishes no neighborhood file for these states.
NO_NEIGHBORHOOD_FILE = frozenset({"DF", "TO"})
NAME_FIELD = "NM_BAIRRO"
CODE_FIELD = "CD_MUN"
NEIGHBORHOOD_LICENSE = "IBGE, Censo Demográfico 2022 (public data)"
ATTRIBUTION_OSM = "Map data © OpenStreetMap contributors, ODbL"
ATTRIBUTION_LIMITS = "Municipality limits: IBGE"
LAT_RANGE = (-34.0, 6.0)
LON_RANGE = (-75.0, -28.0)
MAX_SUGGESTIONS = 5
HEADER = """\
# Region file made by `house-hunter region` from public IBGE data.
# Nothing in this file is personal.
# Not written, because IBGE does not give them: flood layers, sales data and a
# transit schedule. To add them by hand, copy the matching sections of
# config/regions/porto_alegre.yaml.
"""


class RegionError(Exception):
    """A region file cannot be made; the message says why."""


def parse_place(place: str) -> tuple[str, str]:
    """ "Canoas, RS" -> ("Canoas", "RS"). Raises RegionError for other formats."""
    match = re.fullmatch(r"\s*([^,]+?)\s*,\s*([A-Za-z]{2})\s*", place)
    if match is None or not re.search(r"[^\W\d_]", match.group(1)):
        raise RegionError(f"the place must be 'City, UF' (for example 'Canoas, RS'), got {place!r}")
    uf = match.group(2).upper()
    if uf not in UFS:
        raise RegionError(f"unknown state code {uf!r}; use one of: {', '.join(UFS)}")
    return match.group(1), uf


def region_id(city: str, uf: str) -> str:
    """Unaccented lowercase city, runs of other characters as "_", then "_" and the UF."""
    plain = unicodedata.normalize("NFKD", city)
    plain = "".join(c for c in plain if not unicodedata.combining(c)).lower()
    return f"{re.sub(r'[^a-z0-9]+', '_', plain)}_{uf.lower()}"


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _get_json(client: PoliteClient, url: str) -> Any:
    response = client.get(url)
    if not response.ok:
        raise RegionError(f"IBGE answered HTTP {response.status} for {url}")
    try:
        return json.loads(response.text())
    except ValueError as exc:
        raise RegionError(f"IBGE did not send JSON for {url}") from exc


def municipalities_of(data: object, uf: str) -> list[dict[str, Any]]:
    """The municipality list of a state, checked: each has an integer id and a name."""
    if not isinstance(data, list) or not data:
        raise RegionError(f"the IBGE municipality list of {uf} has an unexpected shape")
    for item in data:
        if not isinstance(item, dict) or not _is_int(item.get("id")):
            raise RegionError(f"the IBGE municipality list of {uf} has an unexpected shape")
        if not isinstance(item.get("nome"), str):
            raise RegionError(f"the IBGE municipality list of {uf} has an unexpected shape")
    return data


def find_municipality(municipalities: list[dict[str, Any]], city: str, uf: str) -> dict[str, Any]:
    """The one municipality whose name matches ``city`` (accents and case ignored)."""
    key = name_key(city)
    matches = [m for m in municipalities if name_key(m["nome"]) == key]
    if len(matches) == 1:
        return matches[0]
    if matches:
        listed = ", ".join(f"{m['nome']} ({m['id']})" for m in matches)
        raise RegionError(f"several municipalities match {city!r} in {uf}: {listed}")
    by_key: dict[str, str] = {}
    for m in municipalities:
        by_key.setdefault(name_key(m["nome"]), m["nome"])
    close = difflib.get_close_matches(key, list(by_key), n=MAX_SUGGESTIONS)
    hint = f"; did you mean: {', '.join(by_key[k] for k in close)}?" if close else ""
    raise RegionError(f"no municipality named {city!r} in {uf}{hint}")


def _floor2(value: float) -> float:
    # Round off float noise first (-29.57 * 100 is not exact), then move outward.
    return math.floor(round(value * 100, 6)) / 100


def _ceil2(value: float) -> float:
    return math.ceil(round(value * 100, 6)) / 100


def bbox_from_metadata(data: object, code: int) -> tuple[float, float, float, float]:
    """(south, west, north, east) from the two corners IBGE gives, rounded outward."""
    entry = None
    if isinstance(data, list):
        entry = next(
            (i for i in data if isinstance(i, dict) and str(i.get("id")) == str(code)), None
        )
    corners = entry.get("regiao-limitrofe") if entry else None
    if not isinstance(corners, list) or len(corners) < 2:
        raise RegionError(f"the IBGE metadata of {code} has an unexpected shape")
    lats: list[float] = []
    lons: list[float] = []
    for point in corners:
        lat = point.get("latitude") if isinstance(point, dict) else None
        lon = point.get("longitude") if isinstance(point, dict) else None
        if not (_is_number(lat) and _is_number(lon)):
            raise RegionError(f"the IBGE boundary of {code} has a point that is not a number")
        if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]):
            raise RegionError(f"the IBGE boundary of {code} is outside Brazil: {lat}, {lon}")
        lats.append(float(lat))
        lons.append(float(lon))
    return (_floor2(min(lats)), _floor2(min(lons)), _ceil2(max(lats)), _ceil2(max(lons)))


def _dump(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _render(
    rid: str,
    official: str,
    uf: str,
    bbox: tuple[float, float, float, float],
    neighborhoods: dict[str, Any] | None,
    sources: list[str],
    settings: dict[str, dict[str, str]],
) -> str:
    south, west, north, east = bbox
    parts = [
        HEADER,
        _dump({"id": rid, "name": f"{official}, {uf}, Brazil", "country": "BR"}),
        "# Bounding box of the municipality, rounded outward to 0.01 degree:"
        " [south, west, north, east]\n",
        f"bbox: [{south!r}, {west!r}, {north!r}, {east!r}]\n\n",
    ]
    if neighborhoods is None:
        parts.append(
            "# No named neighborhoods for this city in the IBGE file (or IBGE publishes\n"
            "# none for this state): neighborhoods stay 'to confirm'.\n"
        )
    else:
        parts.append(
            "# Official neighborhood limits: the rows of this city in the state file.\n"
            + _dump({"neighborhoods": neighborhoods})
        )
    parts.append(
        "\n# Listing sites that showed this city when the file was made (none: empty).\n"
        + _dump({"sources": sources})
        + _dump({"source_settings": settings})
        + "\n"
    )
    limits = "Municipality and neighborhood limits: IBGE" if neighborhoods else ATTRIBUTION_LIMITS
    parts.append(_dump({"attribution": [ATTRIBUTION_OSM, limits]}))
    return "".join(parts)


def _publish(draft: Path, target: Path) -> None:
    if target.exists():
        raise RegionError(f"{target} already exists; delete it first to make it again")
    try:
        os.link(draft, target)  # fails, rather than overwrites, if the target appears
    except FileExistsError as exc:
        raise RegionError(f"{target} already exists; delete it first to make it again") from exc
    except OSError:  # no hard links on this file system
        if target.exists():
            raise RegionError(f"{target} already exists; delete it first") from None
        os.replace(draft, target)


def _write_checked(regions_dir: Path, rid: str, text: str, target: Path) -> None:
    """Validate the text as the region file it will be, then move it into place."""
    # load_region wants the file name to equal the id, so the draft gets that name
    # inside a folder of its own, which is removed in every case.
    staging = Path(tempfile.mkdtemp(prefix=".region-", dir=regions_dir))
    try:
        draft = staging / f"{rid}.yaml"
        draft.write_text(text, encoding="utf-8")
        problems: list[str] = []
        region = load_region(draft, problems)
        if region is None or problems:
            listed = "\n".join(f"- {p}" for p in problems)
            raise RegionError(f"the region file does not validate:\n{listed}")
        _publish(draft, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _neighborhood_names(features: list[Any]) -> list[str]:
    names = {str(f.attributes.get(NAME_FIELD) or "").strip() for f in features}
    return sorted(names - {""})


def run_region(
    place: str,
    regions_dir: Path,
    layers_dir: Path,
    *,
    client: PoliteClient,
    report: Callable[[str], None] = print,
    find_sources: Callable[[str, str], dict[str, dict[str, str]] | None] | None = None,
) -> Path:
    """Write config/regions/<id>.yaml for "City, UF" from IBGE data and return its path.

    ``find_sources(official_city_name, uf)`` returns {source: settings} for the
    listing sites of the city; None or {} means no site. Raises RegionError for
    a place that cannot be used or a file that cannot be made, and FetchError
    when the client refuses a request.
    """
    city, uf = parse_place(place)
    rid = region_id(city, uf)
    regions_dir = Path(regions_dir)
    layers_dir = Path(layers_dir)
    if not regions_dir.is_dir():
        raise RegionError(f"the regions folder does not exist: {regions_dir}")
    target = regions_dir / f"{rid}.yaml"
    if target.exists():
        raise RegionError(f"{target} already exists; delete it first to make it again")

    municipalities = municipalities_of(_get_json(client, MUNICIPALITIES_URL.format(uf=uf)), uf)
    found = find_municipality(municipalities, city, uf)
    official, code = found["nome"], int(found["id"])
    report(f"found {official}, {uf}: IBGE code {code}")

    bbox = bbox_from_metadata(_get_json(client, METADATA_URL.format(code=code)), code)
    report(f"bbox: south {bbox[0]}, west {bbox[1]}, north {bbox[2]}, east {bbox[3]}")

    downloaded: Path | None = None
    try:
        neighborhoods: dict[str, Any] | None = None
        if uf in NO_NEIGHBORHOOD_FILE:
            report(f"IBGE publishes no neighborhood file for {uf}: neighborhoods stay 'to confirm'")
        else:
            layer = layers_dir / neighborhoods_name(rid)  # the file locate will use
            if not layer.exists():
                layers_dir.mkdir(parents=True, exist_ok=True)
                url = NEIGHBORHOODS_URL.format(uf=uf)
                report(f"downloading {url} (once) into {layer} ...")
                client.download(url, layer)
                downloaded = layer
            layer_spec = {"name_field": NAME_FIELD, "where": {CODE_FIELD: str(code)}}
            try:
                features = read_neighborhoods(layer, layer_spec)
            except LayerError as exc:
                hint = "" if downloaded else f" (delete {layer} to download it again)"
                raise RegionError(
                    f"cannot read the neighborhood file {layer}: {exc}{hint}"
                ) from exc
            names = _neighborhood_names(features)
            if not names:
                report(f"no named neighborhoods for {official} in the IBGE file: 'to confirm'")
                if downloaded is not None:
                    downloaded.unlink(missing_ok=True)
                    downloaded = None
            else:
                report(f"neighborhoods: {len(names)} (Census 2022)")
                neighborhoods = {
                    "source": "shapefile_zip",
                    "url": NEIGHBORHOODS_URL.format(uf=uf),
                    "name_field": NAME_FIELD,
                    "where": {CODE_FIELD: str(code)},
                    "license": NEIGHBORHOOD_LICENSE,
                }

        found_sources = find_sources(official, uf) if find_sources is not None else None
        if found_sources is not None and not isinstance(found_sources, dict):
            raise RegionError("find_sources must return a mapping of source to settings")
        settings = dict(found_sources or {})
        if settings:
            report(f"sources: {', '.join(settings)}")
        else:
            report("no listing site known for this city: sources stay empty")

        text = _render(rid, official, uf, bbox, neighborhoods, list(settings), settings)
        _write_checked(regions_dir, rid, text, target)
    except BaseException:
        if downloaded is not None:
            downloaded.unlink(missing_ok=True)
        raise

    report(f"wrote {target}")
    report(
        "this region lacks: flood layers (the flood criterion stays off); "
        "sales data (buy searches compare with the listings); "
        "a transit schedule (places by straight-line distance only)"
    )
    return target
