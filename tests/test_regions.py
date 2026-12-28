"""Region files from IBGE data, with a fake transport and downloader (no network)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml
from test_shapefile import LAT0, LON0, _files, _orient, _polygon_content, _project, _square, _zip

from househunter import regions
from househunter.config import load_region
from househunter.http import FetchError, PoliteClient, RawResponse
from househunter.regions import (
    NEIGHBORHOODS_URL,
    RegionError,
    bbox_from_metadata,
    find_municipality,
    parse_place,
    region_id,
    run_region,
)

CODE = 9100001
OTHER_CODE = 9100002
DF_CODE = 9300001
MUNICIPALITIES = [
    {"id": CODE, "nome": "Vale Exemplo"},
    {"id": OTHER_CODE, "nome": "Vila Açude"},
    {"id": 9100003, "nome": "Monte Teste"},
]
MUNICIPALITIES_RS = "https://servicodados.ibge.gov.br/api/v1/localidades/estados/RS/municipios"
MUNICIPALITIES_DF = "https://servicodados.ibge.gov.br/api/v1/localidades/estados/DF/municipios"
METADATA_URL = f"https://servicodados.ibge.gov.br/api/v3/malhas/municipios/{CODE}/metadados"
NEIGHBORHOODS_RS = NEIGHBORHOODS_URL.format(uf="RS")
IBGE_HOSTS = {"servicodados.ibge.gov.br", "geoftp.ibge.gov.br"}
LAYER = "vale_exemplo_rs-neighborhoods.zip"  # the name the locate step uses
METADATA_OTHER = f"https://servicodados.ibge.gov.br/api/v3/malhas/municipios/{OTHER_CODE}/metadados"


def metadata(points=None, code=CODE) -> bytes:
    points = points or [
        {"longitude": -51.3032, "latitude": -29.9323},
        {"longitude": -51.0119, "latitude": -30.2694},
    ]
    return json.dumps(
        [{"id": str(code), "nivel-geografico": "município", "regiao-limitrofe": points}]
    ).encode()


def neighborhood_zip(tmp_path: Path, rows=None) -> bytes:
    """A state file: two named areas of Vale Exemplo and one of another city."""
    rows = rows or [
        ["Bairro Exemplo", str(CODE)],
        ["Centro Exemplo", str(CODE)],
        ["Outro Bairro", str(OTHER_CODE)],
    ]
    contents = []
    for i in range(len(rows)):
        square = _orient(_project(_square(LON0 + 0.01 * i, LAT0, 0.004)), clockwise=True)
        contents.append(_polygon_content([square]))
    fields = [("NM_BAIRRO", "C", 30, 0), ("CD_MUN", "C", 7, 0)]
    return _zip(tmp_path, _files(contents, rows, fields=fields), "ibge.zip").read_bytes()


class Fake:
    """Routes URLs to canned answers and records every request."""

    def __init__(self, routes=None, downloads=None):
        self.routes = dict(routes or {})
        self.downloads = dict(downloads or {})
        self.requested: list[str] = []
        self.downloaded: list[str] = []

    def transport(self, url, headers, timeout, max_bytes):
        self.requested.append(url)
        if url.endswith("/robots.txt"):
            return RawResponse(200, url, {}, b"User-agent: *\nAllow: /\n")
        status, body = self.routes.get(url, (404, b""))
        return RawResponse(status, url, {"content-type": "application/json"}, body)

    def downloader(self, url, headers, timeout, dest, max_bytes):
        self.requested.append(url)
        self.downloaded.append(url)
        if url not in self.downloads:
            return RawResponse(404, url, {}, b"")
        dest.write_bytes(self.downloads[url])
        return RawResponse(200, url, {}, b"")

    def client(self) -> PoliteClient:
        t = [0.0]
        return PoliteClient(
            delay_seconds=2,
            max_requests_per_host=50,
            transport=self.transport,
            downloader=self.downloader,
            clock=lambda: t[0],
            sleep=lambda s: t.__setitem__(0, t[0] + s),
            now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
        )


def setup(tmp_path: Path, routes=None, downloads=None):
    """A fake IBGE that knows Vale Exemplo (RS), and empty folders for the output and layers."""
    base = {
        MUNICIPALITIES_RS: (200, json.dumps(MUNICIPALITIES).encode()),
        METADATA_URL: (200, metadata()),
        METADATA_OTHER: (200, metadata(code=OTHER_CODE)),
    }
    base.update(routes or {})
    regions_dir = tmp_path / "regions"
    regions_dir.mkdir()
    return Fake(base, downloads), regions_dir, tmp_path / "layers"


def run(place, fake, regions_dir, layers_dir, **kwargs):
    lines: list[str] = []
    path = run_region(
        place, regions_dir, layers_dir, client=fake.client(), report=lines.append, **kwargs
    )
    return path, lines


def with_neighborhoods(tmp_path: Path, rows=None, **kwargs):
    return setup(tmp_path, downloads={NEIGHBORHOODS_RS: neighborhood_zip(tmp_path, rows)}, **kwargs)


def test_happy_path_writes_a_region_that_loads(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    seen = []

    def find_sources(name, uf):
        seen.append((name, uf))
        return {"guarida": {"city": "vale-exemplo"}}

    path, lines = run("Vale Exemplo, RS", fake, regions_dir, layers_dir, find_sources=find_sources)

    assert path == regions_dir / "vale_exemplo_rs.yaml"
    assert seen == [("Vale Exemplo", "RS")]
    problems: list[str] = []
    region = load_region(path, problems)
    assert problems == []
    assert region.id == "vale_exemplo_rs"
    assert region.name == "Vale Exemplo, RS, Brazil"
    assert region.country == "BR"
    assert region.bbox == (-30.27, -51.31, -29.93, -51.01)
    assert region.neighborhoods["where"] == {"CD_MUN": str(CODE)}
    assert region.neighborhoods["name_field"] == "NM_BAIRRO"
    assert region.neighborhoods["url"] == NEIGHBORHOODS_RS
    assert region.sources == ("guarida",)
    assert region.source_settings == {"guarida": {"city": "vale-exemplo"}}
    assert region.flood_layers == {}
    assert region.sales is None and region.transit is None
    assert (layers_dir / LAYER).exists()
    assert any(line.startswith("wrote ") and str(path) in line for line in lines)
    assert any(line == "neighborhoods: 2 (Census 2022)" for line in lines)
    assert {urlsplit(u).hostname for u in fake.requested} == IBGE_HOSTS
    # What IBGE does not give is left out, and the report says so.
    assert "flood_layers" not in yaml.safe_load(path.read_text(encoding="utf-8"))
    assert any("flood layers" in line for line in lines)
    assert any("sales data" in line for line in lines)
    assert any("transit schedule" in line for line in lines)


def test_accents_and_case_do_not_matter(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    path, _ = run("  vila  ACUDE , rs ", fake, regions_dir, layers_dir)
    assert path.name == "vila_acude_rs.yaml"
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["name"] == "Vila Açude, RS, Brazil"


@pytest.mark.parametrize(
    ("city", "expected"),
    [
        ("Canoas", "canoas_rs"),
        ("São Jerônimo", "sao_jeronimo_rs"),
        ("Mont'Serrat", "mont_serrat_rs"),
        ("Santa  Maria", "santa_maria_rs"),
    ],
)
def test_region_id(city, expected):
    assert region_id(city, "RS") == expected


@pytest.mark.parametrize(
    "place", ["Canoas RS", "Canoas, Rio Grande", "Canoas,", ", RS", "123, RS", "", "Canoas, R1"]
)
def test_wrong_place_format_is_refused(place):
    with pytest.raises(RegionError, match="City, UF"):
        parse_place(place)


def test_unknown_uf_is_refused():
    with pytest.raises(RegionError, match="unknown state code 'XX'"):
        parse_place("Canoas, XX")


def test_city_not_found_suggests_close_names(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path)
    with pytest.raises(RegionError) as info:
        run("Vale Exempla, RS", fake, regions_dir, layers_dir)
    assert "no municipality named 'Vale Exempla' in RS" in str(info.value)
    assert "Vale Exemplo" in str(info.value)


def test_suggestions_are_at_most_five():
    many = [{"id": 9200000 + i, "nome": f"Cidade Teste {i}"} for i in range(9)]
    with pytest.raises(RegionError) as info:
        find_municipality(many, "Cidade Tests", "RS")
    assert str(info.value).count("Cidade Teste") == 5


def test_several_matches_are_reported():
    twins = [{"id": 1, "nome": "Vale Gêmeo"}, {"id": 2, "nome": "VALE GEMEO"}]
    with pytest.raises(RegionError, match="several municipalities match"):
        find_municipality(twins, "vale gemeo", "RS")


def test_existing_target_is_refused_before_any_request(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path)
    (regions_dir / "vale_exemplo_rs.yaml").write_text("keep\n", encoding="utf-8")
    with pytest.raises(RegionError, match="already exists"):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert fake.requested == []
    assert (regions_dir / "vale_exemplo_rs.yaml").read_text(encoding="utf-8") == "keep\n"


def test_missing_regions_folder_is_refused_before_any_request(tmp_path):
    fake, _, layers_dir = setup(tmp_path)
    with pytest.raises(RegionError, match="regions folder does not exist"):
        run("Vale Exemplo, RS", fake, tmp_path / "missing", layers_dir)
    assert fake.requested == []


def test_non_200_status_is_refused(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path, routes={MUNICIPALITIES_RS: (500, b"oops")})
    with pytest.raises(RegionError, match="HTTP 500"):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert list(regions_dir.iterdir()) == []


def test_a_refused_request_propagates_as_fetch_error(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path, routes={MUNICIPALITIES_RS: (403, b"no")})
    with pytest.raises(FetchError):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b"[]",
        b'[{"id": "9100001", "nome": "Vale Exemplo"}]',
        b'[{"id": 9100001}]',
        b"not json",
    ],
)
def test_unexpected_municipality_list_is_refused(tmp_path, body):
    fake, regions_dir, layers_dir = setup(tmp_path, routes={MUNICIPALITIES_RS: (200, body)})
    with pytest.raises(RegionError):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert list(regions_dir.iterdir()) == []


def _corners(*points) -> bytes:
    return json.dumps(
        [
            {
                "id": str(CODE),
                "regiao-limitrofe": [
                    dict(zip(("latitude", "longitude"), p, strict=True)) for p in points
                ],
            }
        ]
    ).encode()


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        json.dumps([{"id": "9100001"}]).encode(),
        _corners((-30.0, -51.0)),  # one corner only
        _corners((-30.0, -51.0), ("x", -51.0)),  # not a number
        _corners((-30.0, -51.0), (-40.0, -51.0)),  # south of the range
        _corners((-30.0, -51.0), (-29.0, 10.0)),  # east of the range
        _corners((-30.0, -51.0), (float("nan"), -51.0)),  # not finite
    ],
)
def test_unexpected_metadata_is_refused(tmp_path, body):
    fake, regions_dir, layers_dir = setup(tmp_path, routes={METADATA_URL: (200, body)})
    with pytest.raises(RegionError):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert list(regions_dir.iterdir()) == []


def test_bbox_rounds_outward_to_two_decimals():
    data = json.loads(
        metadata(
            [
                {"latitude": -30.271, "longitude": -51.3099},
                {"latitude": -29.9301, "longitude": -51.0101},
            ]
        )
    )
    assert bbox_from_metadata(data, CODE) == (-30.28, -51.31, -29.93, -51.01)


def test_bbox_exact_values_are_kept():
    data = json.loads(
        metadata(
            [
                {"latitude": -30.0, "longitude": -51.0},
                {"latitude": -29.0, "longitude": -50.0},
            ]
        )
    )
    assert bbox_from_metadata(data, CODE) == (-30.0, -51.0, -29.0, -50.0)


def test_bbox_ignores_float_noise():
    # 0.29 * 100 is 28.999999999999996 and 0.55 * 100 is 55.00000000000001: without
    # the rounding guard the south would become 0.28 and the north 0.56.
    data = json.loads(
        metadata(
            [
                {"latitude": 0.29, "longitude": -51.0},
                {"latitude": 0.55, "longitude": -50.0},
            ]
        )
    )
    assert bbox_from_metadata(data, CODE) == (0.29, -51.0, 0.55, -50.0)


def test_bbox_uses_every_corner_and_only_its_own_municipality():
    data = json.loads(
        metadata(
            [
                {"latitude": -30.0, "longitude": -51.0},
                {"latitude": -29.5, "longitude": -50.5},
                {"latitude": -29.9, "longitude": -51.4},
            ]
        )
    )
    assert bbox_from_metadata(data, CODE) == (-30.0, -51.4, -29.5, -50.5)
    with pytest.raises(RegionError):
        bbox_from_metadata(data, OTHER_CODE)


def test_written_region_keeps_the_rounded_bbox(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    path, _ = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    problems: list[str] = []
    assert load_region(path, problems).bbox == (-30.27, -51.31, -29.93, -51.01)
    assert problems == []


def test_cd_mun_stays_text_after_a_yaml_round_trip(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    path, _ = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    text = path.read_text(encoding="utf-8")
    assert "CD_MUN: '9100001'" in text
    data = yaml.safe_load(text)
    assert data["neighborhoods"]["where"] == {"CD_MUN": "9100001"}
    assert isinstance(data["neighborhoods"]["where"]["CD_MUN"], str)


def test_only_the_two_ibge_hosts_are_requested(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert {urlsplit(u).hostname for u in fake.requested} == IBGE_HOSTS
    assert fake.downloaded == [NEIGHBORHOODS_RS]


def test_distrito_federal_is_skipped_without_a_download(tmp_path):
    df = [{"id": DF_CODE, "nome": "Ponte Alta"}]
    fake, regions_dir, layers_dir = setup(
        tmp_path,
        routes={
            MUNICIPALITIES_DF: (200, json.dumps(df).encode()),
            f"https://servicodados.ibge.gov.br/api/v3/malhas/municipios/{DF_CODE}/metadados": (
                200,
                metadata(code=DF_CODE),
            ),
        },
    )
    path, lines = run("Ponte Alta, DF", fake, regions_dir, layers_dir)
    assert fake.downloaded == []
    assert not layers_dir.exists()
    assert any("publishes no neighborhood file for DF" in line for line in lines)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "neighborhoods" not in data
    problems: list[str] = []
    assert load_region(path, problems) is not None and problems == []


def test_city_without_named_neighborhoods_leaves_the_section_out(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(
        tmp_path, [["Outro Bairro", str(OTHER_CODE)]]
    )
    path, lines = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert "neighborhoods" not in yaml.safe_load(path.read_text(encoding="utf-8"))
    assert not (layers_dir / LAYER).exists()  # downloaded by this run, so removed
    assert any("'to confirm'" in line for line in lines)
    problems: list[str] = []
    assert load_region(path, problems).neighborhoods == {}
    assert problems == []


def test_existing_layer_is_reused_and_never_deleted(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path)
    layers_dir.mkdir()
    (layers_dir / LAYER).write_bytes(neighborhood_zip(tmp_path))
    path, _ = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert fake.downloaded == []
    assert (layers_dir / LAYER).exists()
    assert load_region(path, []) is not None


def test_existing_layer_without_named_neighborhoods_is_kept(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path)
    layers_dir.mkdir()
    (layers_dir / LAYER).write_bytes(
        neighborhood_zip(tmp_path, [["Outro Bairro", str(OTHER_CODE)]])
    )
    path, lines = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert fake.downloaded == []
    assert (layers_dir / LAYER).exists()
    assert any("'to confirm'" in line for line in lines)
    assert "neighborhoods" not in yaml.safe_load(path.read_text(encoding="utf-8"))


def test_unreadable_existing_layer_is_refused_and_kept(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path)
    layers_dir.mkdir()
    (layers_dir / LAYER).write_bytes(b"not a zip")
    with pytest.raises(RegionError, match="to download it again"):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert (layers_dir / LAYER).exists()
    assert fake.downloaded == []
    assert list(regions_dir.iterdir()) == []


def test_downloaded_bad_file_is_removed(tmp_path):
    fake, regions_dir, layers_dir = setup(tmp_path, downloads={NEIGHBORHOODS_RS: b"not a zip"})
    with pytest.raises(RegionError, match="cannot read the neighborhood file"):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    assert fake.downloaded == [NEIGHBORHOODS_RS]
    assert not (layers_dir / LAYER).exists()
    assert list(regions_dir.iterdir()) == []


def test_downloaded_file_is_removed_when_a_later_step_fails(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)

    def broken(name, uf):
        raise RuntimeError("site lookup failed")

    with pytest.raises(RuntimeError):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir, find_sources=broken)
    assert not (layers_dir / LAYER).exists()
    assert list(regions_dir.iterdir()) == []


def test_file_that_does_not_validate_leaves_nothing_behind(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)

    def empty_setting(name, uf):
        return {"guarida": {"city": ""}}

    with pytest.raises(RegionError, match="does not validate"):
        run("Vale Exemplo, RS", fake, regions_dir, layers_dir, find_sources=empty_setting)
    assert list(regions_dir.iterdir()) == []
    assert not (layers_dir / LAYER).exists()


@pytest.mark.parametrize("found", [None, {}])
def test_no_known_site_writes_empty_sources(tmp_path, found):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    path, lines = run(
        "Vale Exemplo, RS", fake, regions_dir, layers_dir, find_sources=lambda n, u: found
    )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["sources"] == []
    assert data["source_settings"] == {}
    assert any("no listing site known" in line for line in lines)
    assert load_region(path, []).sources == ()


def test_find_sources_gets_the_official_name_and_uf(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    calls = []

    def find_sources(name, uf):
        calls.append((name, uf))
        return {"alpha": {"city": "vale-exemplo"}, "beta": {}}

    path, _ = run("vale exemplo, rs", fake, regions_dir, layers_dir, find_sources=find_sources)
    assert calls == [("Vale Exemplo", "RS")]
    region = load_region(path, [])
    assert region.sources == ("alpha", "beta")
    assert region.source_settings == {"alpha": {"city": "vale-exemplo"}, "beta": {}}


def test_attribution_and_neighborhood_license_are_written(tmp_path):
    fake, regions_dir, layers_dir = with_neighborhoods(tmp_path)
    path, _ = run("Vale Exemplo, RS", fake, regions_dir, layers_dir)
    region = load_region(path, [])
    assert region.attribution == (
        "Map data © OpenStreetMap contributors, ODbL",
        "Municipality and neighborhood limits: IBGE",
    )
    assert region.neighborhoods["license"] == "IBGE, Censo Demográfico 2022 (public data)"


def test_neighborhood_url_is_the_state_file_of_the_census():
    assert NEIGHBORHOODS_RS == (
        "https://geoftp.ibge.gov.br/organizacao_do_territorio/malhas_territoriais/"
        "malhas_de_setores_censitarios__divisoes_intramunicipais/censo_2022/bairros/shp/"
        "UF/RS_bairros_CD2022.zip"
    )
    assert regions.NO_NEIGHBORHOOD_FILE == {"DF", "TO"}


def test_the_state_file_address_keeps_the_folder_named_uf():
    # "UF" is the folder's real name, not a placeholder.
    assert NEIGHBORHOODS_URL.format(uf="SC").endswith("/bairros/shp/UF/SC_bairros_CD2022.zip")
