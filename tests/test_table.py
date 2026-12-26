"""Tests for the table merge: managed columns change, user columns never do."""

from __future__ import annotations

import time

import pytest

from househunter.table import TableError, column_index, merge

MANAGED = ["Rank", "Imóvel", "Preço", "Link"]
KEY = "Imóvel"


def test_empty_existing_writes_managed_header_and_rows():
    out = merge([], MANAGED, KEY, [{"Imóvel": "A-1", "Rank": 1, "Preço": 300000}])

    assert out == [["Rank", "Imóvel", "Preço", "Link"], [1, "A-1", 300000, None]]


def test_update_keeps_user_columns_byte_for_byte_after_user_moved_them():
    # The user moved "Notas da visita" between managed columns and sorted rows differently.
    existing = [
        ["Rank", "Notas da visita", "Imóvel", "Status", "Preço", "Link"],
        [9, "janela ótima", "B-2", "visitado", 410000, "http://b"],
        ["", "linha só do usuário", None, None, None, None],
        [5, "sem visita", "A-1", "", 380000, "http://a"],
    ]
    new_rows = [
        {"Imóvel": "A-1", "Rank": 1, "Preço": 370000, "Link": "http://a2"},
        {"Imóvel": "B-2", "Rank": 2, "Preço": 405000, "Link": "http://b2"},
    ]

    out = merge(existing, MANAGED, KEY, new_rows)

    assert out[0] == existing[0]
    # User rows and cells are unchanged: B-2 keeps its row position relative to A-1.
    assert out[1] == [2, "janela ótima", "B-2", "visitado", 405000, "http://b2"]
    assert out[2] == existing[2]
    assert out[3] == [1, "sem visita", "A-1", "", 370000, "http://a2"]


def test_new_managed_column_is_appended_in_managed_order():
    existing = [["Imóvel", "Status"], ["A-1", "ver depois"]]
    managed = ["Imóvel", "Rank", "Score"]

    out = merge(existing, managed, KEY, [{"Imóvel": "A-1", "Rank": 1, "Score": 88.5}])

    assert out == [["Imóvel", "Status", "Rank", "Score"], ["A-1", "ver depois", 1, 88.5]]


def test_managed_column_dropped_from_list_becomes_user_column():
    existing = [["Rank", "Imóvel", "Preço"], [1, "A-1", 300000]]
    managed = ["Imóvel", "Rank"]  # "Preço" is no longer managed

    out = merge(existing, managed, KEY, [{"Imóvel": "A-1", "Rank": 2}])

    assert out[0] == ["Rank", "Imóvel", "Preço"]
    assert out[1] == [2, "A-1", 300000]  # Preço is not written any more


def test_gone_rows_are_marked_and_keep_their_notes():
    existing = [
        ["Imóvel", "Rank", "Status", "Notas da visita"],
        ["A-1", 1, "visitado", "gostei da cozinha"],
        ["B-2", 2, "", "barulho da rua"],
    ]

    out = merge(
        existing,
        ["Imóvel", "Rank", "Situação"],
        KEY,
        [{"Imóvel": "A-1", "Rank": 1}],
        gone_column="Situação",
        gone_value="saiu do anúncio",
    )

    assert out[1] == ["A-1", 1, "visitado", "gostei da cozinha", None]
    assert out[2] == ["B-2", 2, "", "barulho da rua", "saiu do anúncio"]


def test_gone_rows_are_kept_unchanged_without_gone_column():
    existing = [["Imóvel", "Rank", "Notas"], ["B-2", 2, "ligar"]]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [])

    assert out == [["Imóvel", "Rank", "Notas"], ["B-2", 2, "ligar"]]


def test_user_rows_without_key_are_kept_exactly():
    existing = [
        ["Imóvel", "Rank", "Notas"],
        ["A-1", 1, "x"],
        [None, None, "lembrete meu"],
        ["", "", "outro lembrete"],
    ]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [{"Imóvel": "A-1", "Rank": 3}])

    assert out[2] == [None, None, "lembrete meu"]
    assert out[3] == ["", "", "outro lembrete"]


def test_duplicate_keys_in_existing_raise():
    existing = [["Imóvel", "Notas"], ["A-1", "um"], ["A-1", "dois"]]

    with pytest.raises(TableError, match="(?i)A-1"):
        merge(existing, ["Imóvel", "Rank"], KEY, [])


def test_duplicate_header_names_raise_and_are_named():
    existing = [["Imóvel", "Notas", "Notas "], ["A-1", "x", "y"]]

    with pytest.raises(TableError, match="Notas"):
        merge(existing, ["Imóvel"], KEY, [])


def test_key_column_missing_from_managed_raises():
    with pytest.raises(TableError):
        merge([], ["Rank"], KEY, [])


def test_gone_column_must_be_managed():
    with pytest.raises(TableError):
        merge([], MANAGED, KEY, [], gone_column="Status")


def test_new_rows_appended_in_order_with_user_cells_empty():
    existing = [["Imóvel", "Notas"], ["A-1", "x"]]
    new_rows = [
        {"Imóvel": "C-3", "Rank": 1},
        {"Imóvel": "B-2", "Rank": 2},
    ]

    out = merge(existing, ["Imóvel", "Rank"], KEY, new_rows)

    assert out == [
        ["Imóvel", "Notas", "Rank"],
        ["A-1", "x", None],
        ["C-3", None, 1],
        ["B-2", None, 2],
    ]


def test_new_row_without_key_or_with_empty_key_raises():
    with pytest.raises(TableError):
        merge([], MANAGED, KEY, [{"Rank": 1}])
    with pytest.raises(TableError):
        merge([], MANAGED, KEY, [{"Imóvel": "  ", "Rank": 1}])


def test_duplicate_keys_in_new_rows_raise():
    with pytest.raises(TableError):
        merge([], MANAGED, KEY, [{"Imóvel": "A-1"}, {"Imóvel": "A-1"}])


def test_new_row_setting_unmanaged_column_raises():
    with pytest.raises(TableError):
        merge([], MANAGED, KEY, [{"Imóvel": "A-1", "Status": "x"}])


def test_managed_column_absent_from_dict_keeps_its_value():
    existing = [["Imóvel", "Rank", "Preço", "Notas"], ["A-1", 4, 300000, "ok"]]

    out = merge(existing, ["Imóvel", "Rank", "Preço"], KEY, [{"Imóvel": "A-1", "Rank": 1}])

    assert out[1] == ["A-1", 1, 300000, "ok"]


def test_managed_value_none_in_dict_clears_the_managed_cell():
    existing = [["Imóvel", "Rank", "Notas"], ["A-1", 4, "ok"]]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [{"Imóvel": "A-1", "Rank": None}])

    assert out[1] == ["A-1", None, "ok"]


def test_ragged_rows_are_padded_and_short_rows_read_none():
    existing = [["Imóvel", "Rank", "Notas", "Status"], ["A-1"], ["B-2", 2, "n"]]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [{"Imóvel": "A-1", "Rank": 1}])

    assert out[1] == ["A-1", 1, None, None]
    assert out[2] == ["B-2", 2, "n", None]
    assert all(len(row) == 4 for row in out)


def test_value_in_column_without_header_is_kept():
    existing = [["Imóvel", "Rank"], ["A-1", 1, "anotação sem título"], ["B-2", 2]]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [{"Imóvel": "A-1", "Rank": 3}])

    assert out[0] == ["Imóvel", "Rank", ""]
    assert out[1] == ["A-1", 3, "anotação sem título"]
    assert out[2] == ["B-2", 2, None]


def test_trailing_none_beyond_header_is_dropped():
    existing = [["Imóvel", "Rank"], ["A-1", 1, None, None]]

    out = merge(existing, ["Imóvel", "Rank"], KEY, [])

    assert out == [["Imóvel", "Rank"], ["A-1", 1]]


def test_column_index_matches_after_strip():
    assert column_index(["Rank", " Notas da visita "], "Notas da visita") == 1
    assert column_index(["Rank"], "Status") is None


def test_input_is_not_modified():
    existing = [["Imóvel", "Rank"], ["A-1", 1]]
    snapshot = [list(row) for row in existing]

    merge(existing, ["Imóvel", "Rank"], KEY, [{"Imóvel": "A-1", "Rank": 2}])

    assert existing == snapshot


def test_two_thousand_rows_by_thirty_columns_is_fast():
    user_cols = [f"U{i}" for i in range(26)]
    managed = ["Imóvel", "Rank", "Preço", "Link"]
    header = ["Imóvel", "Rank", "Preço", "Link", *user_cols]
    existing = [header]
    for r in range(2000):
        existing.append(
            [f"A-{r}", r, 1000.0 + r, f"http://x/{r}", *[f"n{r}-{c}" for c in range(26)]]
        )
    new_rows = [
        {"Imóvel": f"A-{r}", "Rank": 2000 - r, "Preço": 2.0, "Link": "http://y"}
        for r in range(0, 2000, 2)
    ] + [{"Imóvel": f"Z-{r}", "Rank": r} for r in range(200)]

    start = time.perf_counter()
    out = merge(existing, managed, KEY, new_rows, gone_column="Link", gone_value="saiu")
    elapsed = time.perf_counter() - start

    assert len(out) == 1 + 2000 + 200
    assert elapsed < 1.0
