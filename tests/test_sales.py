"""Reference prices from a sales file, with invented sales (no real records)."""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

import pytest

from househunter.sales import (
    SalesError,
    SalesFormat,
    SalesRule,
    format_from_mapping,
    parse_date,
    parse_number,
    references,
)

TODAY = date(2026, 12, 28)
HEADER = "guia;data;pago;valor;area;bairro;parte;tipo;ano;rua"
FMT = SalesFormat(
    price="valor",
    area="area",
    neighborhood="bairro",
    date="data",
    paid_date="pago",
    share="parte",
    kind="tipo",
    kinds=("APARTAMENTO",),
    year_built="ano",
)
RULE = SalesRule(months=18, min_area_m2=50, max_area_m2=150, max_year_built=1980)


def sale(
    *,
    guia: str = "1",
    data: str = "2026-01-05",
    pago: str = "2026-01-10",
    valor: str = "300000",
    area: str = "50",
    bairro: str = "ALFA",
    parte: str = "100",
    tipo: str = "APARTAMENTO",
    ano: str = "1970",
    rua: str = "Rua Invented",
) -> str:
    return ";".join([guia, data, pago, valor, area, bairro, parte, tipo, ano, rua])


def base_rows(bairro: str = "ALFA", data: str = "2026-01-05") -> list[str]:
    """Five valid sales in ALFA with unit prices 5000, 6000, 7000, 8000, 9000."""
    return [
        sale(guia=str(i), valor=str(v * 50), bairro=bairro, data=data)
        for i, v in enumerate([5000, 6000, 7000, 8000, 9000], start=1)
    ]


def write(path: Path, rows: list[str], header: str = HEADER, encoding: str = "utf-8") -> Path:
    path.write_bytes(("\n".join([header, *rows]) + "\n").encode(encoding))
    return path


def run(
    tmp_path: Path,
    rows: list[str],
    *,
    fmt: SalesFormat = FMT,
    rule: SalesRule = RULE,
    today: date = TODAY,
) -> dict:
    return references([write(tmp_path / "vendas.csv", rows)], fmt, rule, today)


# --- numbers and dates -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234.56", 1234.56),
        ("1.234,56", 1234.56),
        ("1.234.567,89", 1234567.89),
        ("1,234.5", 1234.5),
        ("1234", 1234.0),
        ("1234,5", 1234.5),
        ("1.234.567", 1234567.0),
        ("  68.34 ", 68.34),
        ("-5", -5.0),
    ],
)
def test_parse_number_accepts_both_formats(text: str, expected: float) -> None:
    assert parse_number(text) == pytest.approx(expected)


@pytest.mark.parametrize(
    "text", ["", "abc", "1.234", "1,234", "12.34.5", "1,23.4,5", "1.23.456", "1..2", "12,"]
)
def test_parse_number_skips_ambiguous_or_bad_numbers(text: str) -> None:
    assert parse_number(text) is None


def test_parse_date_formats_and_time_suffix() -> None:
    assert parse_date("2026-03-04") == date(2026, 3, 4)
    assert parse_date("04/03/2026") == date(2026, 3, 4)
    assert parse_date("2026-03-04 10:30:00") == date(2026, 3, 4)
    assert parse_date("2026-03-04T10:30:00.123") == date(2026, 3, 4)
    assert parse_date("2026-02-30") is None
    assert parse_date("04-03-2026") is None
    assert parse_date("") is None


# --- medians and quartiles ----------------------------------------------------


def test_median_and_inclusive_quartiles_of_five(tmp_path: Path) -> None:
    refs = run(tmp_path, base_rows())
    ref = refs["alfa"]
    # unit prices 5000..9000: median 7000, inclusive quartiles 6000 and 8000
    assert ref.price_per_m2 == 7000.0
    assert ref.low == 6000.0
    assert ref.high == 8000.0
    assert ref.samples == 5
    assert ref.neighborhood == "ALFA"


def test_median_and_quartiles_of_six_are_interpolated(tmp_path: Path) -> None:
    rows = [
        sale(guia=str(i), valor=str(v * 50))
        for i, v in enumerate([4000, 5000, 6000, 7000, 8000, 9000], start=1)
    ]
    ref = run(tmp_path, rows)["alfa"]
    # median (6000 + 7000) / 2 = 6500; quartiles at positions 1.25 and 3.75
    assert ref.price_per_m2 == 6500.0
    assert ref.low == 5250.0
    assert ref.high == 7750.0


def test_reference_is_rounded_to_two_decimals(tmp_path: Path) -> None:
    rows = [sale(guia=str(i), valor=str(v), area="3") for i, v in enumerate([10, 10, 11, 11, 11])]
    ref = run(tmp_path, rows, rule=SalesRule(months=18))["alfa"]
    # unit prices 10/3, 10/3, 11/3, 11/3, 11/3 -> median 11/3
    assert ref.price_per_m2 == round(11 / 3, 2)


# --- skip rules, one at a time ------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"valor": "0"},
        {"valor": "-300000"},
        {"valor": "abc"},
        {"valor": "1.234"},  # ambiguous thousands or decimals
        {"area": "0"},
        {"area": "1,500"},  # ambiguous
        {"data": "2024-01-01"},  # outside the window
        {"data": "2027-01-01"},  # after today
        {"data": "not a date"},
        {"pago": ""},  # not paid
        {"pago": "   "},
        {"parte": "50"},  # half of the property
        {"parte": ""},
        {"tipo": "CASA"},
        {"area": "49.9"},  # below the rule's minimum
        {"area": "150.1"},  # above the rule's maximum
        {"ano": "0"},
        {"ano": ""},
        {"ano": "1981"},
        {"bairro": "   "},
        {"bairro": "-"},
    ],
)
def test_each_skip_rule_drops_the_row(tmp_path: Path, bad: dict[str, str]) -> None:
    rows = base_rows() + [sale(guia="99", **bad)]
    ref = run(tmp_path, rows)["alfa"]
    assert ref.samples == 5
    assert ref.price_per_m2 == 7000.0


def test_share_of_99_percent_counts(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="99", parte="99.5")]
    assert run(tmp_path, rows)["alfa"].samples == 6


def test_unpaid_rows_are_skipped_only_when_paid_date_is_configured(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="99", pago="")]
    assert run(tmp_path, rows)["alfa"].samples == 5
    no_paid = SalesFormat(**{**FMT.__dict__, "paid_date": None})
    assert run(tmp_path, rows, fmt=no_paid)["alfa"].samples == 6


def test_year_is_not_checked_without_max_year_built(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="99", ano="")]
    rule = SalesRule(months=18, min_area_m2=50, max_area_m2=150)
    assert run(tmp_path, rows, rule=rule)["alfa"].samples == 6


def test_year_built_equal_to_the_maximum_counts(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="99", ano="1980")]
    assert run(tmp_path, rows)["alfa"].samples == 6


def test_kind_is_compared_ignoring_case_and_accents(tmp_path: Path) -> None:
    fmt = SalesFormat(**{**FMT.__dict__, "kinds": ("RESIDÊNCIA",)})
    rows = [
        sale(guia=str(i), tipo="residencia", valor=str(v * 50))
        for i, v in enumerate([5000, 6000, 7000, 8000, 9000], start=1)
    ]
    assert run(tmp_path, rows, fmt=fmt)["alfa"].samples == 5


# --- neighborhood names ---------------------------------------------------------


def test_neighborhood_names_join_by_case_accents_and_spacing(tmp_path: Path) -> None:
    rows = [
        sale(guia="1", valor="250000", bairro="Bom Fim"),
        sale(guia="2", valor="300000", bairro="BOM  FIM"),
        sale(guia="3", valor="350000", bairro="bom fim."),
        sale(guia="4", valor="400000", bairro="BÔM FIM"),
        sale(guia="5", valor="450000", bairro="Bom Fim"),
    ]
    refs = run(tmp_path, rows)
    assert list(refs) == ["bomfim"]
    assert refs["bomfim"].neighborhood == "Bom Fim"  # first seen
    assert refs["bomfim"].samples == 5


def test_abbreviations_join_full_names(tmp_path: Path) -> None:
    rows = [
        sale(guia=str(i), valor=str(v * 50), bairro=name)
        for i, (v, name) in enumerate(
            zip(
                [5000, 6000, 7000, 8000, 9000],
                ["CEL. ALFA", "Coronel Alfa", "CEL ALFA", "Cel Alfa", "CORONEL ALFA"],
                strict=True,
            ),
            start=1,
        )
    ]
    refs = run(tmp_path, rows)
    assert list(refs) == ["coronelalfa"]


# --- duplicates -------------------------------------------------------------------


def test_identical_rows_in_one_file_count_once(tmp_path: Path) -> None:
    rows = base_rows() + [base_rows()[0]]
    assert run(tmp_path, rows)["alfa"].samples == 5


def test_identical_rows_in_two_files_count_once(tmp_path: Path) -> None:
    first = write(tmp_path / "a.csv", base_rows())
    second = write(tmp_path / "b.csv", base_rows()[:3])
    refs = references([first, second], FMT, RULE, TODAY)
    assert refs["alfa"].samples == 5


def test_rows_differing_in_another_column_both_count(tmp_path: Path) -> None:
    # same price, area and date; only the street differs, so they are two sales
    rows = base_rows() + [
        sale(guia="99", valor="350000", rua="Rua Um"),
        sale(guia="99", valor="350000", rua="Rua Dois"),
    ]
    assert run(tmp_path, rows)["alfa"].samples == 7


# --- files --------------------------------------------------------------------------


def test_zip_with_one_csv_is_read(tmp_path: Path) -> None:
    csv_path = write(tmp_path / "vendas.csv", base_rows())
    archive = tmp_path / "vendas.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(csv_path, arcname="itbi-2026.csv")
    refs = references([archive], FMT, RULE, TODAY)
    assert refs["alfa"].samples == 5


def test_zip_with_two_csv_files_is_rejected(tmp_path: Path) -> None:
    csv_path = write(tmp_path / "vendas.csv", base_rows())
    archive = tmp_path / "vendas.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(csv_path, arcname="a.csv")
        zf.write(csv_path, arcname="b.csv")
    with pytest.raises(SalesError, match="exactly one"):
        references([archive], FMT, RULE, TODAY)


def test_zip_without_csv_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "vendas.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("notes.txt", "nothing here")
    with pytest.raises(SalesError, match="exactly one"):
        references([archive], FMT, RULE, TODAY)


def test_other_file_types_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "vendas.xlsx"
    path.write_bytes(b"")
    with pytest.raises(SalesError, match=r"\.csv or \.zip"):
        references([path], FMT, RULE, TODAY)


def test_bom_is_stripped_from_the_header(tmp_path: Path) -> None:
    path = tmp_path / "vendas.csv"
    path.write_bytes(("\ufeff" + HEADER + "\n" + "\n".join(base_rows()) + "\n").encode("utf-8"))
    assert references([path], FMT, RULE, TODAY)["alfa"].samples == 5


def test_latin1_file_with_declared_encoding(tmp_path: Path) -> None:
    rows = [
        sale(guia=str(i), valor=str(v * 50), bairro="BELÉM")
        for i, v in enumerate([5000, 6000, 7000, 8000, 9000], start=1)
    ]
    path = write(tmp_path / "vendas.csv", rows, encoding="latin-1")
    fmt = SalesFormat(**{**FMT.__dict__, "encoding": "latin-1"})
    refs = references([path], fmt, RULE, TODAY)
    assert refs["belem"].neighborhood == "BELÉM"


def test_undecodable_file_names_the_encoding(tmp_path: Path) -> None:
    rows = [sale(bairro="BELÉM")]
    path = write(tmp_path / "vendas.csv", rows, encoding="latin-1")
    with pytest.raises(SalesError, match="latin-1|utf-8"):
        references([path], FMT, RULE, TODAY)


def test_missing_column_is_named(tmp_path: Path) -> None:
    header = HEADER.replace("area", "metragem")
    path = write(tmp_path / "vendas.csv", base_rows(), header=header)
    with pytest.raises(SalesError, match="'area'"):
        references([path], FMT, RULE, TODAY)


def test_delimiter_is_configurable(tmp_path: Path) -> None:
    rows = [row.replace(";", ",") for row in base_rows()]
    path = write(tmp_path / "vendas.csv", rows, header=HEADER.replace(";", ","))
    fmt = SalesFormat(**{**FMT.__dict__, "delimiter": ","})
    assert references([path], fmt, RULE, TODAY)["alfa"].samples == 5


# --- window -----------------------------------------------------------------------


def test_window_starts_exactly_months_back(tmp_path: Path) -> None:
    # 18 months before 2026-12-28 is 2025-06-28
    rows = base_rows() + [sale(guia="1", data="2025-06-28")]
    assert run(tmp_path, rows)["alfa"].samples == 6
    rows = base_rows() + [sale(guia="2", data="2025-06-27")]
    assert run(tmp_path, rows)["alfa"].samples == 5


def test_window_clamps_to_end_of_month(tmp_path: Path) -> None:
    # 6 months before 2026-08-31 is 2026-02-28 (February has no 31st)
    rule = SalesRule(months=6)
    today = date(2026, 8, 31)
    rows = base_rows(data="2026-07-01")
    assert (
        run(tmp_path, rows + [sale(data="2026-02-28")], rule=rule, today=today)["alfa"].samples == 6
    )
    assert (
        run(tmp_path, rows + [sale(data="2026-02-27")], rule=rule, today=today)["alfa"].samples == 5
    )


def test_today_itself_counts(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="1", data="2026-12-28")]
    assert run(tmp_path, rows)["alfa"].samples == 6


# --- outliers and minimum samples ----------------------------------------------


def test_unit_prices_far_from_the_median_are_dropped(tmp_path: Path) -> None:
    # unit prices 1 and 50000 join the five: median 7000, bounds 1400 and 35000
    rows = base_rows() + [sale(guia="8", valor="2500000"), sale(guia="9", valor="50")]
    ref = run(tmp_path, rows)["alfa"]
    assert ref.samples == 5
    assert ref.price_per_m2 == 7000.0
    assert ref.high == 8000.0


def test_unit_price_exactly_at_the_bound_is_kept(tmp_path: Path) -> None:
    rows = base_rows() + [sale(guia="8", valor=str(35000 * 50))]
    assert run(tmp_path, rows)["alfa"].samples == 6


def test_neighborhood_below_min_samples_is_absent(tmp_path: Path) -> None:
    rows = base_rows()[:4]
    assert run(tmp_path, rows) == {}


def test_min_samples_is_configurable(tmp_path: Path) -> None:
    rows = base_rows()[:4]
    rule = SalesRule(months=18, min_area_m2=50, max_area_m2=150, max_year_built=1980, min_samples=4)
    assert run(tmp_path, rows, rule=rule)["alfa"].samples == 4


def test_single_sale_gives_equal_quartiles(tmp_path: Path) -> None:
    rule = SalesRule(months=18, min_samples=1)
    ref = run(tmp_path, [sale(valor="300000", area="50")], rule=rule)["alfa"]
    assert (ref.price_per_m2, ref.low, ref.high, ref.samples) == (6000.0, 6000.0, 6000.0, 1)


def test_neighborhoods_are_separate(tmp_path: Path) -> None:
    rows = base_rows("ALFA") + [
        sale(guia=f"b{i}", valor=str(v * 50), bairro="BETA")
        for i, v in enumerate([1000, 1000, 1000, 1000, 1000], start=1)
    ]
    refs = run(tmp_path, rows)
    assert refs["alfa"].price_per_m2 == 7000.0
    assert refs["beta"].price_per_m2 == 1000.0


def test_wrong_rule_is_rejected(tmp_path: Path) -> None:
    no_year = SalesFormat(**{**FMT.__dict__, "year_built": None})
    with pytest.raises(SalesError, match="year_built"):
        run(tmp_path, base_rows(), fmt=no_year)
    with pytest.raises(SalesError, match="min_samples"):
        run(tmp_path, base_rows(), rule=SalesRule(min_samples=0))


# --- format mapping ---------------------------------------------------------------------


def test_format_from_mapping_builds_the_format() -> None:
    fmt = format_from_mapping(
        {
            "price": "valor",
            "area": "area",
            "neighborhood": "bairro",
            "date": "data",
            "kind": "tipo",
            "kinds": ["APARTAMENTO"],
            "paid_date": None,
            "delimiter": ",",
        }
    )
    assert fmt.kinds == ("APARTAMENTO",)
    assert fmt.paid_date is None
    assert fmt.delimiter == ","
    assert fmt.encoding == "utf-8"


def test_format_from_mapping_names_unknown_keys() -> None:
    with pytest.raises(SalesError, match="colour, shape"):
        format_from_mapping(
            {"price": "a", "area": "b", "neighborhood": "c", "date": "d", "shape": 1, "colour": 2}
        )


def test_format_from_mapping_names_missing_keys() -> None:
    with pytest.raises(SalesError, match="area, date"):
        format_from_mapping({"price": "a", "neighborhood": "c"})


def test_format_from_mapping_rejects_bad_values() -> None:
    base = {"price": "a", "area": "b", "neighborhood": "c", "date": "d"}
    with pytest.raises(SalesError, match="encoding"):
        format_from_mapping({**base, "encoding": "no-such-codec"})
    with pytest.raises(SalesError, match="kinds"):
        format_from_mapping({**base, "kinds": "APARTAMENTO"})
    with pytest.raises(SalesError, match="delimiter"):
        format_from_mapping({**base, "delimiter": ";;"})
    with pytest.raises(SalesError, match="price"):
        format_from_mapping({**base, "price": ""})


# --- names the city cuts or abbreviates --------------------------------------------

RAW_FORMAT = {"price": "valor", "area": "area", "neighborhood": "bairro", "date": "data"}


def test_a_cut_name_is_read_as_the_official_one(tmp_path: Path) -> None:
    fmt = format_from_mapping({**RAW_FORMAT, "names": {"VILA DE EXEMP": "Vila de Exemplo"}})
    path = tmp_path / "s.csv"
    rows = base_rows("VILA DE EXEMP")[:3] + base_rows("Vila de Exemplo")[3:]
    path.write_text("\n".join([HEADER, *rows]), encoding="utf-8")
    refs = references([path], fmt, SalesRule(), TODAY)
    assert list(refs) == ["viladeexemplo"]  # both spellings are one neighborhood
    assert refs["viladeexemplo"].samples == 5
    assert refs["viladeexemplo"].neighborhood == "Vila de Exemplo"


@pytest.mark.parametrize(
    ("names", "message"),
    [
        (["ALFA"], "must map"),
        ({"ALFA": 3}, "text on both sides"),
        ({"ALFA": " "}, "empty names"),
        ({"VL ALFA": "Vila Alfa", "Vl. Alfa": "Outra"}, "two official names"),
    ],
)
def test_bad_names_are_refused(names, message) -> None:
    with pytest.raises(SalesError, match=message):
        format_from_mapping({**RAW_FORMAT, "names": names})


# --- damaged files and odd zips -----------------------------------------------------


def test_a_damaged_zip_is_a_sales_error(tmp_path: Path) -> None:
    path = tmp_path / "s.zip"
    text = "\n".join([HEADER, *(sale(guia=str(i), rua=f"Rua {i * 7919}") for i in range(3000))])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("s.csv", text)
    data = bytearray(path.read_bytes())
    middle = len(data) // 2
    data[middle : middle + 200] = b"\xff" * 200
    path.write_bytes(bytes(data))
    with pytest.raises(SalesError, match="cannot read"):
        references([path], FMT, RULE, TODAY)


def test_macos_leftovers_in_a_zip_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "s.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("s.csv", "\n".join([HEADER, *base_rows()]))
        archive.writestr("__MACOSX/._s.csv", b"\x00\x05")
    assert references([path], FMT, RULE, TODAY)["alfa"].samples == 5


def test_the_same_sale_in_files_with_another_column_order_counts_once(tmp_path: Path) -> None:
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    rows = [HEADER, *base_rows()]
    first.write_text("\n".join(rows), encoding="utf-8")
    turned = [";".join(reversed(row.split(";"))) for row in rows]
    second.write_text("\n".join(turned), encoding="utf-8")
    assert references([first, second], FMT, RULE, TODAY)["alfa"].samples == 5
