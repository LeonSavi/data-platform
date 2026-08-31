"""Generate a synthetic stand-in for the work share.

The real source is a mapped V: drive full of company data, which can never be
committed to a public repo or copied onto a personal laptop. So the repo ships
a *generator* instead: deterministic fake data with the same awkward shapes the
real thing has - hive partitions, multi-part datasets, a stray CSV, Outlook
exports, a PDF report, an operational spreadsheet whose second sheet has no
header row, and one deliberately broken file so the incident pipeline has
something to fail on.

Everything here is invented. No real schema, counterparty or mailbox appears.
"""

from __future__ import annotations

import textwrap
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from dp_core.settings import Settings

__all__ = ["seed_source"]

TRADE_DATES = ("2026-08-01", "2026-08-02", "2026-08-03")


def seed_source(root: Path, *, rows: int = 5000) -> list[str]:
    """Write the sample tree under *root*. Returns the relative paths created."""
    import duckdb

    root = Path(root).expanduser().resolve()
    for sub in ("finance", "reference", "mailbox", "reports", "operations"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    con = duckdb.connect()
    try:
        _write_parquet_sources(con, root, rows)
    finally:
        con.close()

    _write_mailbox(root / "mailbox")
    _write_report(root / "reports" / "monthly-summary.pdf")
    _write_agenda(root / "operations" / "agenda.xlsx")

    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# --------------------------------------------------------------------------
# tabular
# --------------------------------------------------------------------------


def _write_parquet_sources(con, root: Path, rows: int) -> None:
    """Build every table in SQL so the output is byte-stable across runs."""
    dates = ", ".join(f"DATE '{d}'" for d in TRADE_DATES)

    # Hive-partitioned dataset -> exercises Catalog's partition detection.
    con.execute(f"""
        CREATE TABLE trades AS
        SELECT
            'T' || lpad(i::VARCHAR, 8, '0')                      AS trade_id,
            (list_value({dates}))[(i % {len(TRADE_DATES)}) + 1]  AS dt,
            (list_value('XOSL','XSTO','XCSE','XHEL'))[(i % 4) + 1] AS mic,
            'IS' || lpad(((i * 7919) % 4000)::VARCHAR, 8, '0')   AS isin,
            (list_value('BUY','SELL'))[(i % 2) + 1]              AS side,
            ((i * 31) % 10000 + 1)                               AS quantity,
            round(10 + ((i * 37) % 90000) / 100.0, 2)::DECIMAL(18,4) AS price,
            (list_value('NOK','SEK','DKK','EUR'))[(i % 4) + 1]   AS currency,
            TIMESTAMP '2026-08-01 08:00:00' + INTERVAL (i % 28800) SECOND AS executed_at
        FROM generate_series(1, {rows}) AS t(i)
    """)
    con.execute(f"""
        COPY (SELECT * FROM trades)
        TO '{root / "finance" / "trades"}'
        (FORMAT PARQUET, PARTITION_BY (dt), OVERWRITE_OR_IGNORE, COMPRESSION ZSTD)
    """)

    # Plain single-file table, with nulls so the grid has something to render.
    con.execute(f"""
        COPY (
            SELECT
                'IS' || lpad(i::VARCHAR, 8, '0')        AS isin,
                ((i * 13) % 900000 + 100)               AS units,
                CASE WHEN i % 17 = 0 THEN NULL
                     ELSE round(((i * 41) % 50000) / 100.0, 2) END::DOUBLE AS market_value,
                DATE '2026-08-03'                       AS as_of
            FROM generate_series(1, 4000) AS t(i)
        ) TO '{root / "finance" / "positions.parquet"}' (FORMAT PARQUET, COMPRESSION ZSTD)
    """)

    con.execute(f"""
        COPY (
            SELECT
                'IS' || lpad(i::VARCHAR, 8, '0')                        AS isin,
                'Instrument ' || i                                      AS name,
                (list_value('EQUITY','BOND','FUND','ETF'))[(i % 4) + 1] AS asset_class,
                (list_value('NO','SE','DK','FI'))[(i % 4) + 1]          AS domicile,
                (i % 5 = 0)                                             AS is_restricted
            FROM generate_series(1, 4000) AS t(i)
        ) TO '{root / "reference" / "instruments.parquet"}' (FORMAT PARQUET, COMPRESSION ZSTD)
    """)

    # A loose CSV, because there is always a loose CSV.
    con.execute(f"""
        COPY (
            SELECT
                'CP' || lpad(i::VARCHAR, 4, '0')                     AS counterparty_id,
                'Counterparty ' || i                                 AS legal_name,
                (list_value('XOSL','XSTO','XCSE','XHEL'))[(i % 4) + 1] AS primary_mic,
                (list_value('A','AA','BBB','BB'))[(i % 4) + 1]       AS rating
            FROM generate_series(1, 120) AS t(i)
        ) TO '{root / "reference" / "counterparties.csv"}' (FORMAT CSV, HEADER)
    """)


# --------------------------------------------------------------------------
# email
# --------------------------------------------------------------------------


def _write_mailbox(mailbox: Path) -> None:
    base = datetime(2026, 8, 1, 6, 30, tzinfo=UTC)
    for offset, date_str in enumerate(TRADE_DATES):
        msg = EmailMessage()
        msg["Subject"] = f"Daily NAV - {date_str}"
        msg["From"] = "nav-reporting@example-fund.invalid"
        msg["To"] = "operations@example-fund.invalid"
        msg["Date"] = format_datetime(base + timedelta(days=offset))
        msg["Message-ID"] = f"<nav-{date_str}@example-fund.invalid>"
        msg.set_content(
            textwrap.dedent(f"""\
                Daily NAV summary for {date_str}.

                Fund:            Example Nordic Equity
                NAV per unit:    {120.55 + offset * 0.42:.4f}
                Total net assets: {1_204_500_000 + offset * 3_150_000:,}
                Units in issue:  {9_991_204 + offset * 1_100:,}

                Generated automatically. Do not reply.
            """)
        )
        (mailbox / f"{date_str}-daily-nav.eml").write_bytes(msg.as_bytes())

    # Deliberately broken: the headers promise a base64 body and then deliver
    # bytes that are not base64. Phase 4's incident bundle needs a repeatable
    # failure, and "a vendor sent us a corrupt export" is the realistic one.
    (mailbox / "2026-08-04-corrupt.eml").write_bytes(
        b"Subject: Daily NAV - 2026-08-04\r\n"
        b"From: nav-reporting@example-fund.invalid\r\n"
        b"To: operations@example-fund.invalid\r\n"
        b"Date: Not A Real Date\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Transfer-Encoding: base64\r\n"
        b"\r\n"
        b"!!!! this is not base64 !!!!\r\n"
    )


# --------------------------------------------------------------------------
# pdf
# --------------------------------------------------------------------------


def _write_report(path: Path) -> None:
    """A minimal but genuinely valid PDF 1.4, hand-assembled.

    Small enough to keep the repo dependency-free, real enough that pypdf can
    extract text from it in the pipeline tests.
    """
    lines = [
        "Example Nordic Equity - Monthly Summary",
        "",
        "Period:            August 2026",
        "NAV per unit:      121.39",
        "Total net assets:  1,210,800,000 NOK",
        "Trades settled:    5,000",
        "",
        "This document is synthetic test data.",
    ]
    text_ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
    for line in lines:
        escaped = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        text_ops.append(f"({escaped}) Tj T*")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref_at}\n%%EOF\n".encode()

    path.write_bytes(bytes(out))


# --------------------------------------------------------------------------
# operational agenda
# --------------------------------------------------------------------------

# Every company, ISIN, instrument type and index code below is invented. The
# real workbook's codes are the division's own taxonomy and belong nowhere near
# a public repo - see rule 2 in AGENTS.md.
# The header of the synthetic workbook. It is also the default value of
# DP_AGENDA_COLUMNS, and a test asserts the two match - if they drift, the
# sample tree stops testing the header contract.
#
# Invented, but shaped like a real operational header so the parser is exercised
# properly: one hyphenated name, one ending in "?", two opaque short codes, and
# a three-step completion sequence.
# The DEFAULT, deliberately - not Settings().agenda_header. On the work machine
# DP_AGENDA_COLUMNS holds the real header, and the synthetic workbook must keep
# describing itself rather than pretending to be the real one.
AGENDA_HEADER = [n.strip() for n in Settings.model_fields["agenda_columns"].default.split(",")]


def _write_agenda(path: Path) -> None:
    """The operational agenda: a headed pipeline sheet plus a headerless calendar.

    Shaped to hurt, because the real one does. Between them these rows cover
    every date form the parser has to survive (an exact day, a bare year, a
    quarter, a quarter range, an uncertain month, TBA and one that simply does
    not parse), a Products cell with no pipe, one that repeats a code, one
    holding prose instead of codes, and a blank ISIN.
    """
    from dp_core.xlsx_write import write_workbook

    pipeline = [
        AGENDA_HEADER,
        [
            "TBA",
            "2027",
            "Corp & Idx",
            "CA",
            "Fjord Industrials",
            "IS00000101",
            "Spin-off",
            "Marine systems segment spin-off",
            "FUT OPTN | NRDX50 NRDXAL EQBROAD GRNIDX ",
            "23/06/2026",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            "TBA",
            "TBA",
            "Corp & Idx",
            "CA",
            "Nordlys Pharma",
            "IS00000202",
            "(Reverse) Stock Split",
            "from 250 to 1",
            "FUT | SMLCAP",
            "Track the Corporate Action",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            "TBA",
            "4Q27-1Q28",
            "Corp & Idx",
            "CA",
            "Vestland Marine",
            "IS00000303",
            "Merger/Acquisition",
            "1.16 new shares per 1 old share",
            "FUT OPTN SWAP | NRDX50 EQBROAD REIT30 BNKIDX",
            "Track the Corporate Action",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            "TBA",
            "Oct 2027?",
            "Corp & Idx",
            "CA",
            "Aurora Telecom",
            "IS00000404",
            "Spin-off",
            "Infrastructure division carve-out",
            "OPTN | TECHX EQBROAD",
            "12/05/2026",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            "TBA",
            "3Q27",
            "Corp & Idx",
            "CA",
            "Bright Harbour REIT",
            "IS00000505",
            "Merger/Acquisition",
            "Implied price of 54.17 EUR",
            # The real data repeats a code inside one cell; so does this.
            "FUT | REIT30 EQBROAD REIT30 NRDXAL",
            "28/04/2026",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            date(2026, 9, 14),
            date(2026, 9, 17),
            "Idx",
            "CA",
            "Meridian Foods",
            "IS00000606",
            "Ref Data",
            "Name change to Meridian Group",
            # No pipe at all: every token is an index code. This shape is real.
            "EQBROAD SMLCAP GRNIDX",
            "Process in GIS",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            "whenever",
            "TBA",
            "Idx",
            "CA",
            "Kollen Energy",
            "",
            "Special Dividend",
            "Amount to be confirmed",
            "FUT | NRDX50",
            "Track the Corporate Action",
            "ISIN pending allocation",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
    ]

    calendar = [
        [
            date(2027, 1, 4),
            date(2027, 1, 4),
            "Idx",
            "OTHER",
            "Strategy back-up indices",
            "",
            "Other",
            "Turn strategy back-up contribution ON",
            "",
            "Update the survey sheet, strategy tab",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            date(2027, 1, 4),
            date(2027, 1, 7),
            "Idx",
            "OTHER",
            "",
            "",
            "Other",
            "Monthly update - share update included in the daily run",
            # Prose where codes normally go. Parsed as freetext, not shredded.
            "Secondary shares, northern venue",
            "IS00000101, IS00000202, IS00000303",
            "Update shares from the venue file",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            date(2027, 1, 18),
            date(2027, 1, 19),
            "Idx",
            "OTHER",
            "",
            "",
            "Other",
            "Monthly update",
            "Financing adjustment and spread rate",
            "Decide on the update, publish a notice if needed",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            date(2027, 2, 25),
            date(2027, 2, 26),
            "Idx",
            "CA",
            "Sakura Instruments",
            "IS00000707",
            "Special Dividend",
            "JPY 15",
            "EQBROAD NRDXAL ",
            "Process in GIS",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            date(2027, 3, 27),
            date(2027, 3, 30),
            "Idx",
            "CA",
            "Harbour Realty",
            "IS00000808",
            "Special Dividend",
            "30 JPY",
            "REIT30 EQBROAD",
            "Process in GIS",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
    ]

    write_workbook(path, [("Pipeline", pipeline), ("2027-Q1", calendar)])
