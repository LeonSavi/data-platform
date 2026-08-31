"""The operational agenda workbook: corporate actions and the task calendar.

One workbook, several sheets. The first sheet carries a header row; the rest
have the same columns in the same positions with **no header at all**, so every
column here is addressed by index.

That is the whole risk. If someone inserts a column in the first sheet, every
value below shifts by one and every downstream number is quietly wrong. There is
no safe degraded mode for that, so :func:`check_header` raises rather than
landing shifted data - unlike a bad row, which is quarantined and kept.

Three things about the real data drive the parsing:

* **Dates are not dates.** The columns hold ``02/01/2026`` but also ``TBA``,
  ``2025``, ``3Q25``, ``4Q25-1Q26`` and ``Oct 2025?``. :func:`resolve_due`
  turns any of them into a window and never raises.
* **Day comes first.** ``27/03/2026`` settles it. The format is pinned rather
  than inferred, because a workbook that happens to contain only days <= 12
  would otherwise parse as US format and be wrong by months.
* **Products is two lists in one cell.** ``FUT OPTN | IDX100 IDX200`` is
  instruments left of the pipe, indices right of it. Some cells have no pipe,
  and some hold prose rather than codes.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from dagster import (
    AssetCheckResult,
    AssetCheckSeverity,
    AssetExecutionContext,
    AssetOut,
    MaterializeResult,
    MetadataValue,
    asset_check,
    multi_asset,
)

from dp_core.settings import Settings
from dp_pipelines.parquet_io import write_rows
from dp_pipelines.resources import SourceShare, Warehouse

__all__ = [
    "AGENDA_ASSETS",
    "AGENDA_CHECKS",
    "COLUMN_COUNT",
    "Due",
    "check_header",
    "parse_workbook",
    "resolve_due",
    "split_products",
]

GROUP = "extract"

# The bronze column names. Fixed, generic, and deliberately NOT derived from the
# workbook's own header: the source's column names are the schema rule 2 forbids
# publishing, so they stay in DP_AGENDA_COLUMNS (and, on the work machine, in the
# gitignored .env) while everything downstream of here is named generically.
#
# Position is the only thing that connects the two. FIELDS[i] is whatever sits in
# column i+1, whatever the sheet happens to call it.
FIELDS = [
    "date",
    "effective_date",
    "scope",
    "category",
    "company",
    "isin",
    "event_type",
    "details",
    "products",
    "task",
    "comments",
    "ref_a",
    "ref_b",
    "on_hold",
    "stage_1",
    "stage_2",
    "stage_3",
]

#: How many columns the first sheet must have. The names are configurable; the
#: arity is not, because FIELDS is what bronze is written with.
COLUMN_COUNT = len(FIELDS)

AGENDA_ROW_COLUMNS = [
    ("event_id", "VARCHAR"),
    ("sheet_name", "VARCHAR"),
    ("row_number", "INTEGER"),
    *[(name, "VARCHAR") for name in FIELDS],
    ("due_kind", "VARCHAR"),
    ("due_earliest", "DATE"),
    ("due_latest", "DATE"),
    ("due_uncertain", "BOOLEAN"),
    ("effective_kind", "VARCHAR"),
    ("effective_earliest", "DATE"),
    ("effective_latest", "DATE"),
    ("effective_uncertain", "BOOLEAN"),
    ("products_kind", "VARCHAR"),
    ("status", "VARCHAR"),
    ("error", "VARCHAR"),
]

PRODUCT_COLUMNS = [
    ("event_id", "VARCHAR"),
    ("sheet_name", "VARCHAR"),
    ("row_number", "INTEGER"),
    ("token", "VARCHAR"),
    ("token_kind", "VARCHAR"),
    ("position", "INTEGER"),
]

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip

_DMY = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})$")
_YEAR = re.compile(r"^(\d{4})$")
_QUARTER = re.compile(r"^([1-4])\s*Q\s*(\d{2}|\d{4})$", re.I)
_QUARTER_ALT = re.compile(r"^Q\s*([1-4])\s*[/ -]?\s*(\d{2}|\d{4})$", re.I)
_MONTH_YEAR = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{2}|\d{4})$")


@dataclass(frozen=True)
class Due:
    """A date that may be a day, a month, a quarter, a year, or nothing at all.

    ``earliest``/``latest`` bound the window the raw value describes, so a
    quarter and an exact day can be compared with the same SQL.
    """

    raw: str
    kind: str
    earliest: date | None
    latest: date | None
    uncertain: bool


def _two_digit_year(text: str) -> int:
    value = int(text)
    return value if value >= 1000 else 2000 + value


def _quarter_window(quarter: int, year: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    last_day = 31 if end_month in (1, 3, 5, 7, 8, 10, 12) else 30
    if end_month == 2:
        last_day = 29 if (year % 4 == 0 and year % 100 != 0) or year % 400 == 0 else 28
    return date(year, start_month, 1), date(year, end_month, last_day)


def _month_window(month: int, year: int) -> tuple[date, date]:
    if month == 12:
        return date(year, 12, 1), date(year, 12, 31)
    return date(year, month, 1), date(year, month + 1, 1) - _ONE_DAY


_ONE_DAY = date(2000, 1, 2) - date(2000, 1, 1)


def _parse_one(text: str) -> tuple[str, date | None, date | None] | None:
    """One non-range term. Returns (kind, earliest, latest) or None."""
    match = _DMY.match(text)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), _two_digit_year(match.group(3))
        # Day first, always. See the module docstring.
        try:
            resolved = date(year, month, day)
        except ValueError:
            return None
        return "date", resolved, resolved

    match = _YEAR.match(text)
    if match:
        year = int(match.group(1))
        # date() rejects year 0, and "0000" is a real thing to find in a
        # spreadsheet cell. resolve_due promises never to raise.
        if not (date.min.year <= year <= date.max.year):
            return None
        return "year", date(year, 1, 1), date(year, 12, 31)

    match = _QUARTER.match(text) or _QUARTER_ALT.match(text)
    if match:
        quarter, year = int(match.group(1)), _two_digit_year(match.group(2))
        start, end = _quarter_window(quarter, year)
        return "quarter", start, end

    match = _MONTH_YEAR.match(text)
    if match:
        month = _MONTHS.get(match.group(1)[:3].lower())
        if month is None:
            return None
        start, end = _month_window(month, _two_digit_year(match.group(2)))
        return "month", start, end

    return None


def resolve_due(value: Any) -> Due:
    """Turn whatever is in a date cell into a window. Never raises.

    Recognises real date cells, ``dd/mm/yyyy`` text, a bare year, ``3Q25``,
    ``4Q25-1Q26``, ``Oct 2025`` and ``TBA``. A trailing ``?`` marks the value
    uncertain without changing how it parses; so does a range or a ``TBA``.
    """
    if value is None:
        return Due("", "blank", None, None, True)
    if isinstance(value, datetime):
        return Due(value.date().isoformat(), "date", value.date(), value.date(), False)
    if isinstance(value, date):
        return Due(value.isoformat(), "date", value, value, False)

    raw = str(value).strip()
    if not raw:
        return Due("", "blank", None, None, True)

    # A trailing "?" is the author telling you they are not sure. Keep the
    # parse, keep the doubt.
    text = raw
    uncertain = text.endswith("?")
    text = text.rstrip("?").strip()

    if text.upper() in {"TBA", "TBC", "N/A", "NA", "-"}:
        return Due(raw, "tba", None, None, True)

    # A range: "4Q25-1Q26". Split only where both halves parse, so a
    # dd-mm-yyyy date is not mistaken for one.
    for separator in ("-", "/", " to ", "\u2013"):  # the last is an en dash
        if separator in text:
            head, _, tail = text.partition(separator)
            left = _parse_one(head.strip())
            right = _parse_one(tail.strip())
            if left and right and left[1] and right[2]:
                return Due(raw, f"{left[0]}_range", left[1], right[2], True)

    parsed = _parse_one(text)
    if parsed is None:
        return Due(raw, "unparsed", None, None, True)

    kind, earliest, latest = parsed
    return Due(raw, kind, earliest, latest, uncertain or kind != "date")


def split_products(cell: Any) -> tuple[str, list[tuple[str, str]]]:
    """Split a Products cell into ``(kind, [(token, token_kind), ...])``.

    Left of the ``|`` are instrument types, right of it are index codes. A cell
    with no pipe is all index codes - that shape occurs in the real data.

    Cells containing lower-case letters are prose, not codes (the calendar
    sheets reuse this column for free text), and are returned as ``freetext``
    with no tokens rather than being shredded into words. Verify that
    assumption against the real workbook before relying on it: it holds only
    while every code is upper-case.
    """
    raw = "" if cell is None else str(cell).strip()
    if not raw:
        return "blank", []
    if any(character.islower() for character in raw):
        return "freetext", []

    head, pipe, tail = raw.partition("|")
    groups = [("instrument", head), ("index", tail)] if pipe else [("index", head)]

    tokens: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kind, group in groups:
        for token in re.split(r"[\s,;]+", group.strip()):
            if not token or token in seen:
                continue  # the real data repeats a code inside one cell
            seen.add(token)
            tokens.append((token, kind))
    return ("codes" if tokens else "blank"), tokens


class HeaderMismatch(RuntimeError):
    """The first sheet's header is not the contract every sheet is read by."""


def check_header(header: list[Any], expected_names: list[str] | None = None) -> list[str]:
    """Return a list of human-readable problems with a header row. Empty is good.

    *expected_names* defaults to ``DP_AGENDA_COLUMNS``. Pass it explicitly in
    tests so they do not depend on the ambient environment.
    """
    expected_names = expected_names or Settings().agenda_header

    def clean(value: Any) -> str:
        return re.sub(r"\s+", " ", str("" if value is None else value)).strip().lower()

    found = [clean(value) for value in header]
    while found and not found[-1]:
        found.pop()
    expected = [clean(name) for name in expected_names]

    if found == expected:
        return []

    problems = []
    if len(found) != len(expected):
        problems.append(f"expected {len(expected)} columns, found {len(found)}")
    for i, (want, got) in enumerate(zip(expected, found + [""] * len(expected), strict=False)):
        if want != got:
            problems.append(f"column {i + 1}: expected {expected_names[i]!r}, found {got!r}")
    return problems


def parse_workbook(
    sheets: list[tuple[str, list[list[Any]]]],
    expected_names: list[str] | None = None,
) -> tuple[list[list[Any]], list[list[Any]], dict[str, Any]]:
    """Parse every sheet into (event rows, product rows, stats).

    The first sheet's header is validated and skipped; later sheets are read
    positionally from their first row. Rows that are entirely blank are
    dropped, everything else is kept - including rows nothing could be made of,
    which land with ``status <> 'ok'`` so the counts still reconcile.
    """
    if not sheets:
        raise HeaderMismatch("the workbook has no sheets")

    problems = check_header(sheets[0][1][0] if sheets[0][1] else [], expected_names)
    if problems:
        raise HeaderMismatch(
            "the agenda header does not match the expected columns, so every row would be "
            "read from the wrong column:\n  - " + "\n  - ".join(problems)
        )

    events: list[list[Any]] = []
    products: list[list[Any]] = []
    stats = {"sheets": len(sheets), "unparsed_dates": 0, "freetext_products": 0, "rows": 0}

    for sheet_index, (sheet_name, rows) in enumerate(sheets):
        for row_number, row in enumerate(rows, start=1):
            if sheet_index == 0 and row_number == 1:
                continue
            padded = list(row[: len(FIELDS)]) + [None] * max(0, len(FIELDS) - len(row))
            if all(value is None or str(value).strip() == "" for value in padded):
                continue

            event_id = f"{sheet_name}:{row_number}"
            due = resolve_due(padded[0])
            effective = resolve_due(padded[1])
            products_kind, tokens = split_products(padded[8])

            if due.kind == "unparsed":
                stats["unparsed_dates"] += 1
            if products_kind == "freetext":
                stats["freetext_products"] += 1

            status, error = "ok", ""
            if due.kind == "unparsed" or effective.kind == "unparsed":
                status = "unparsed_date"
                error = f"date={due.raw!r} effective={effective.raw!r}"

            events.append(
                [
                    event_id,
                    sheet_name,
                    row_number,
                    *[
                        (
                            ""
                            if value is None
                            else (value.isoformat() if isinstance(value, date) else str(value))
                        ).strip()
                        for value in padded
                    ],
                    due.kind,
                    due.earliest,
                    due.latest,
                    due.uncertain,
                    effective.kind,
                    effective.earliest,
                    effective.latest,
                    effective.uncertain,
                    products_kind,
                    status,
                    error,
                ]
            )
            for position, (token, token_kind) in enumerate(tokens, start=1):
                products.append([event_id, sheet_name, row_number, token, token_kind, position])
            stats["rows"] += 1

    return events, products, stats


def _read_sheets(share: SourceShare, relpath: str) -> list[tuple[str, list[list[Any]]]]:
    """Read every sheet through SourceFS. Values only - calamine cannot write."""
    from python_calamine import CalamineWorkbook

    path = share.resolve(relpath)  # containment checked here
    workbook = CalamineWorkbook.from_path(str(path))
    return [
        (name, workbook.get_sheet_by_name(name).to_python())  # type: ignore[misc]
        for name in workbook.sheet_names
    ]


# One parse, two tables. A multi_asset rather than two assets because the
# workbook is read once and shredded two ways, and rather than one asset
# because dbt's `bronze.agenda_products` source has to map onto a real asset
# key - otherwise the translator invents a second, unconnected node and the
# lineage graph lies. See BronzeSourceTranslator in dbt.py.
@multi_asset(
    outs={
        "bronze_agenda": AssetOut(
            group_name=GROUP,
            kinds={"excel", "parquet"},
            description="The operational agenda workbook, one row per event or task.",
        ),
        "bronze_agenda_products": AssetOut(
            group_name=GROUP,
            kinds={"excel", "parquet"},
            description="Agenda events exploded to one row per instrument or index code.",
        ),
    },
    can_subset=False,
)
def agenda(context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse):
    relpath = Settings().agenda_relpath
    source = share.resolve(relpath)
    sheets = _read_sheets(share, relpath)
    events, products, stats = parse_workbook(sheets)

    target = warehouse.bronze_path("agenda")
    written = write_rows(target, AGENDA_ROW_COLUMNS, events)
    product_target = warehouse.bronze_path("agenda_products")
    product_rows = write_rows(product_target, PRODUCT_COLUMNS, products)

    context.log.info(
        "agenda: %d rows from %d sheets, %d product tokens, %d unparsed dates",
        written,
        stats["sheets"],
        product_rows,
        stats["unparsed_dates"],
    )
    yield MaterializeResult(
        asset_key="bronze_agenda",
        metadata={
            "rows": written,
            "sheets": MetadataValue.json([name for name, _ in sheets]),
            "unparsed_dates": stats["unparsed_dates"],
            "freetext_products": stats["freetext_products"],
            "source_path": MetadataValue.path(str(source)),
            "bronze_path": MetadataValue.path(str(target)),
        },
    )
    yield MaterializeResult(
        asset_key="bronze_agenda_products",
        metadata={
            "rows": product_rows,
            "events_with_codes": len({row[0] for row in products}),
            "distinct_tokens": len({row[3] for row in products}),
            "bronze_path": MetadataValue.path(str(product_target)),
        },
    )


@asset_check(
    asset="bronze_agenda",
    name="agenda_parses_cleanly",
    description="Warns when dates or product cells in the agenda could not be understood.",
)
def agenda_parses_cleanly(share: SourceShare) -> AssetCheckResult:
    """Parse quality, as a first-class signal rather than a log line.

    The header contract is not checked here - a shifted header fails the asset
    itself, because there is no version of "carry on" that is not wrong. This
    check is for the softer case: the header is right and some cells still are
    not understood, which is how the real workbook will drift.
    """
    relpath = Settings().agenda_relpath
    try:
        _, _, stats = parse_workbook(_read_sheets(share, relpath))
    except Exception as exc:
        return AssetCheckResult(
            passed=False,
            severity=AssetCheckSeverity.ERROR,
            metadata={"error": str(exc)[:1000]},
        )

    unparsed = stats["unparsed_dates"]
    return AssetCheckResult(
        passed=unparsed == 0,
        severity=AssetCheckSeverity.WARN,
        metadata={
            "rows": stats["rows"],
            "unparsed_dates": unparsed,
            "freetext_products": stats["freetext_products"],
            "note": MetadataValue.md(
                "Rows with an unreadable date land with `status = 'unparsed_date'` and are "
                "kept, so counts still reconcile. Add the format to `resolve_due` in "
                "`dp_pipelines/agenda.py` when a new one shows up.\n\n"
                "**On the synthetic tree this warns by design**: `dp_core.seed` writes one row "
                "with an unparsable date, the same way it writes one corrupt email."
            ),
        },
    )


AGENDA_ASSETS = [agenda]
AGENDA_CHECKS = [agenda_parses_cleanly]
