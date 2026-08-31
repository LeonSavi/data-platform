"""The agenda workbook: date resolution, product codes, and the header contract.

The header test is the important one. Every sheet after the first has no header
row, so columns are read by position - which means a column inserted upstream
shifts every value silently and no assertion anywhere else would notice.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import duckdb
import pytest
from dagster import materialize

from dp_core.seed import AGENDA_HEADER, _write_agenda
from dp_core.settings import Settings
from dp_core.source import SourceFS
from dp_core.xlsx_write import write_workbook
from dp_pipelines.agenda import (
    AGENDA_ASSETS,
    COLUMN_COUNT,
    HeaderMismatch,
    check_header,
    parse_workbook,
    resolve_due,
    split_products,
)
from dp_pipelines.resources import SourceShare, Warehouse
from tests.conftest import assert_source_unchanged


@pytest.fixture(autouse=True)
def _synthetic_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the header contract to the synthetic workbook.

    Without this the asset tests fail on the work machine, where .env sets
    DP_AGENDA_COLUMNS to the real header - which the sample tree deliberately
    does not match.
    """
    monkeypatch.setenv("DP_AGENDA_COLUMNS", ",".join(AGENDA_HEADER))


# -- dates -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "kind", "earliest", "latest"),
    [
        ("02/01/2026", "date", date(2026, 1, 2), date(2026, 1, 2)),
        ("27/03/2026", "date", date(2026, 3, 27), date(2026, 3, 27)),
        ("2025", "year", date(2025, 1, 1), date(2025, 12, 31)),
        ("3Q25", "quarter", date(2025, 7, 1), date(2025, 9, 30)),
        ("4Q25", "quarter", date(2025, 10, 1), date(2025, 12, 31)),
        ("4Q25-1Q26", "quarter_range", date(2025, 10, 1), date(2026, 3, 31)),
        ("Oct 2025?", "month", date(2025, 10, 1), date(2025, 10, 31)),
        ("Sep 2025?", "month", date(2025, 9, 1), date(2025, 9, 30)),
        ("February 2026", "month", date(2026, 2, 1), date(2026, 2, 28)),
        ("TBA", "tba", None, None),
        ("", "blank", None, None),
        ("whenever", "unparsed", None, None),
    ],
)
def test_resolve_due_covers_every_form_the_workbook_uses(
    raw: str, kind: str, earliest: date | None, latest: date | None
) -> None:
    due = resolve_due(raw)
    assert (due.kind, due.earliest, due.latest) == (kind, earliest, latest)


def test_day_comes_before_month() -> None:
    """The format is pinned, not inferred. A US reading would be wrong by months."""
    # 27 cannot be a month, which is what settles the question for the real file.
    assert resolve_due("27/03/2026").earliest == date(2026, 3, 27)
    # And the ambiguous case must follow the same rule rather than guessing.
    assert resolve_due("02/01/2026").earliest == date(2026, 1, 2)
    assert resolve_due("02/01/2026").earliest != date(2026, 2, 1)


def test_real_date_cells_and_text_cells_both_resolve() -> None:
    """calamine hands back date objects for typed cells and str for typed-in text,
    so the same column arrives mixed."""
    assert resolve_due(date(2026, 3, 27)).kind == "date"
    assert resolve_due(datetime(2026, 3, 27, 9, 30)).earliest == date(2026, 3, 27)
    assert resolve_due("27/03/2026").kind == "date"


def test_an_exact_date_is_certain_and_everything_vaguer_is_not() -> None:
    assert resolve_due("02/01/2026").uncertain is False
    for vague in ("TBA", "2025", "3Q25", "Oct 2025", "4Q25-1Q26", "", "nonsense"):
        assert resolve_due(vague).uncertain is True, vague


@pytest.mark.parametrize(
    "junk",
    ["", "   ", "??", "-", "0/0/0000", "31/02/2026", "13Q99", "2025-", "None", "n/a", "🙂"],
)
def test_resolve_due_never_raises(junk: str) -> None:
    assert resolve_due(junk) is not None


def test_resolve_due_rejects_an_impossible_calendar_date() -> None:
    # 31 February parses structurally and then fails to be a date. It must be
    # reported as unreadable, not silently rolled into March.
    assert resolve_due("31/02/2026").kind == "unparsed"


# -- products --------------------------------------------------------------


def test_pipe_splits_instruments_from_index_codes() -> None:
    kind, tokens = split_products("FUT OPTN | NRDX50 EQBROAD")
    assert kind == "codes"
    assert tokens == [
        ("FUT", "instrument"),
        ("OPTN", "instrument"),
        ("NRDX50", "index"),
        ("EQBROAD", "index"),
    ]


def test_a_cell_with_no_pipe_is_all_index_codes() -> None:
    """This shape occurs in the real workbook and a naive split loses the row."""
    kind, tokens = split_products("IDX100 IDX200 SMLCAP")
    assert kind == "codes"
    assert {token_kind for _, token_kind in tokens} == {"index"}
    assert [token for token, _ in tokens] == ["IDX100", "IDX200", "SMLCAP"]


def test_a_code_repeated_in_one_cell_appears_once() -> None:
    _, tokens = split_products("FUT | REIT30 EQBROAD REIT30")
    assert [token for token, _ in tokens] == ["FUT", "REIT30", "EQBROAD"]


def test_prose_is_not_shredded_into_words() -> None:
    """The calendar sheets reuse the Products column for free text."""
    assert split_products("Secondary shares, northern venue") == ("freetext", [])
    assert split_products("Financing adjustment and spread rate") == ("freetext", [])


def test_blank_and_whitespace_products_are_blank() -> None:
    assert split_products("") == ("blank", [])
    assert split_products(None) == ("blank", [])
    assert split_products("   ") == ("blank", [])


def test_trailing_whitespace_in_the_cell_is_ignored() -> None:
    _, tokens = split_products("FUT OPTN | NRDX50 ")
    assert [token for token, _ in tokens] == ["FUT", "OPTN", "NRDX50"]


# -- the header contract ---------------------------------------------------


def test_the_seed_header_matches_the_configured_default() -> None:
    """If these two drift the sample tree stops testing the header contract.

    The real workbook's header is never a literal in this repo - it is
    DP_AGENDA_COLUMNS, set in a gitignored .env on the work machine. What is
    tracked here describes the synthetic workbook only.
    """
    default = [n.strip() for n in Settings.model_fields["agenda_columns"].default.split(",")]
    assert default == AGENDA_HEADER
    assert len(AGENDA_HEADER) == COLUMN_COUNT


def test_check_header_accepts_case_and_spacing_differences() -> None:
    relaxed = [name.upper().replace(" ", "  ") for name in AGENDA_HEADER]
    assert check_header(relaxed) == []


def test_check_header_accepts_trailing_empty_cells() -> None:
    assert check_header([*AGENDA_HEADER, "", None, ""]) == []


def test_check_header_catches_an_inserted_column() -> None:
    shifted = [*AGENDA_HEADER[:3], "Region", *AGENDA_HEADER[3:]]
    problems = check_header(shifted)
    assert problems
    assert any("column 4" in problem for problem in problems)


def test_check_header_catches_a_renamed_column() -> None:
    renamed = list(AGENDA_HEADER)
    renamed[8] = "Instruments"
    assert any("Products" in problem for problem in check_header(renamed))


def test_a_shifted_header_fails_rather_than_landing_wrong_data(tmp_path: Path) -> None:
    """There is no safe degraded mode: every row would be read a column across."""
    path = tmp_path / "agenda.xlsx"
    write_workbook(
        path,
        [("Pipeline", [[*AGENDA_HEADER[:3], "Region", *AGENDA_HEADER[3:]], ["x"] * 18])],
    )
    from python_calamine import CalamineWorkbook

    workbook = CalamineWorkbook.from_path(str(path))
    sheets = [(n, workbook.get_sheet_by_name(n).to_python()) for n in workbook.sheet_names]

    with pytest.raises(HeaderMismatch) as excinfo:
        parse_workbook(sheets)
    assert "column 4" in str(excinfo.value)


# -- the whole workbook ----------------------------------------------------


@pytest.fixture
def sheets(tmp_path: Path) -> list:
    from python_calamine import CalamineWorkbook

    path = tmp_path / "agenda.xlsx"
    _write_agenda(path)
    workbook = CalamineWorkbook.from_path(str(path))
    return [(n, workbook.get_sheet_by_name(n).to_python()) for n in workbook.sheet_names]


def test_every_sheet_is_read_including_the_headerless_ones(sheets: list) -> None:
    events, _, stats = parse_workbook(sheets)
    assert stats["sheets"] == 2
    read_sheets = {row[1] for row in events}
    assert len(read_sheets) == 2
    # The header row is consumed on the first sheet and nowhere else, so a
    # calendar sheet must not lose its first row.
    assert min(row[2] for row in events if row[1] != "Pipeline") == 1


def test_an_unreadable_date_is_quarantined_not_dropped(sheets: list) -> None:
    events, _, stats = parse_workbook(sheets)
    assert stats["unparsed_dates"] == 1
    quarantined = [row for row in events if row[-2] != "ok"]
    assert len(quarantined) == 1
    # Kept, so the counts still reconcile.
    assert quarantined[0] in events


def test_product_codes_are_exploded_with_their_owning_event(sheets: list) -> None:
    events, products, _ = parse_workbook(sheets)
    event_ids = {row[0] for row in events}
    assert products
    assert {row[0] for row in products} <= event_ids
    assert {row[4] for row in products} == {"instrument", "index"}


def test_a_blank_row_is_skipped(sheets: list) -> None:
    padded = [(sheets[0][0], [*sheets[0][1], [None] * 17, ["", "  ", ""]]), sheets[1]]
    assert parse_workbook(padded)[2]["rows"] == parse_workbook(sheets)[2]["rows"]


# -- the asset -------------------------------------------------------------


@pytest.fixture
def agenda_root(tmp_path: Path) -> Path:
    """A source tree holding just the workbook, plus the lock file Excel leaves
    behind while someone has it open."""
    root = tmp_path / "source"
    (root / "operations").mkdir(parents=True)
    _write_agenda(root / "operations" / "agenda.xlsx")
    (root / "operations" / "~$agenda.xlsx").write_bytes(b"lock")
    return root


def test_the_asset_lands_both_tables(agenda_root: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    result = materialize(
        AGENDA_ASSETS,
        resources={
            "share": SourceShare(root=str(agenda_root)),
            "warehouse": Warehouse(work_root=str(work)),
        },
    )
    assert result.success

    con = duckdb.connect()
    try:
        events = con.execute(
            f"SELECT count(*) FROM read_parquet('{work / 'bronze' / 'agenda.parquet'}')"
        ).fetchone()[0]
        typed = con.execute(
            f"SELECT due_earliest FROM read_parquet('{work / 'bronze' / 'agenda.parquet'}') "
            f"WHERE due_kind = 'date' LIMIT 1"
        ).fetchone()[0]
        tokens = con.execute(
            f"SELECT count(*) FROM read_parquet('{work / 'bronze' / 'agenda_products.parquet'}')"
        ).fetchone()[0]
    finally:
        con.close()

    assert events > 0
    assert tokens > 0
    # A DATE column, not a string: the whole point of resolving dates at ingest.
    assert isinstance(typed, date)


def test_the_asset_does_not_write_to_the_share(agenda_root: Path, tmp_path: Path) -> None:
    fs = SourceFS(agenda_root)
    with assert_source_unchanged(fs):
        result = materialize(
            AGENDA_ASSETS,
            resources={
                "share": SourceShare(root=str(agenda_root)),
                "warehouse": Warehouse(work_root=str(tmp_path / "work")),
            },
        )
    assert result.success
    # The lock file is still exactly as it was; nothing tidied it away.
    assert (agenda_root / "operations" / "~$agenda.xlsx").read_bytes() == b"lock"
