"""Extract assets: the share in, bronze Parquet out.

Every asset here reads through the ``share`` resource and writes only under
``DP_WORK_ROOT``. Nothing in this module can write to the source, and
``tests/test_pipeline.py`` hashes the whole share around a full run to prove it.

Bronze is deliberately dumb - it is a typed copy of what was on the share, with
no business logic. Anything clever happens in dbt, where it is version
controlled, tested and has lineage.
"""

import base64
import binascii
import re
from datetime import datetime
from email import message_from_bytes
from email.utils import parsedate_to_datetime
from typing import Any

import duckdb
from dagster import AssetExecutionContext, MaterializeResult, MetadataValue, asset

from dp_pipelines.parquet_io import write_rows
from dp_pipelines.resources import SourceShare, Warehouse

GROUP = "extract"


# --------------------------------------------------------------------------
# tabular - let DuckDB read the files, but validate the path first
# --------------------------------------------------------------------------


def _copy_tabular(
    context: AssetExecutionContext,
    share: SourceShare,
    warehouse: Warehouse,
    *,
    name: str,
    relpath: str,
    reader: str,
) -> MaterializeResult:
    source = share.resolve(relpath)  # containment checked here
    target = warehouse.bronze_path(name)
    quoted_source = str(source).replace("'", "''")
    quoted_target = str(target).replace("'", "''")

    con = duckdb.connect()
    try:
        expr = reader.format(path=quoted_source)
        con.execute(
            f"COPY (SELECT * FROM {expr}) TO '{quoted_target}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        rows = con.execute(f"SELECT count(*) FROM read_parquet('{quoted_target}')").fetchone()[0]
        cols = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{quoted_target}')").fetchall()
    finally:
        con.close()

    context.log.info("%s: %d rows from %s", name, rows, source)
    return MaterializeResult(
        metadata={
            "rows": rows,
            "columns": len(cols),
            "source_path": MetadataValue.path(str(source)),
            "bronze_path": MetadataValue.path(str(target)),
            "bytes": target.stat().st_size,
            "schema": MetadataValue.md(
                "\n".join(
                    ["| column | type |", "| --- | --- |"] + [f"| {c[0]} | {c[1]} |" for c in cols]
                )
            ),
        }
    )


@asset(
    group_name=GROUP,
    kinds={"duckdb", "parquet"},
    description="Executed trades, hive-partitioned on the share.",
)
def bronze_trades(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    return _copy_tabular(
        context,
        share,
        warehouse,
        name="trades",
        relpath="finance/trades",
        # The three dt= folders read as one relation, with dt as a real column.
        reader="read_parquet('{path}/**/*.parquet', hive_partitioning=1, union_by_name=true)",
    )


@asset(group_name=GROUP, kinds={"duckdb", "parquet"}, description="End-of-day positions.")
def bronze_positions(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    return _copy_tabular(
        context,
        share,
        warehouse,
        name="positions",
        relpath="finance/positions.parquet",
        reader="read_parquet('{path}')",
    )


@asset(group_name=GROUP, kinds={"duckdb", "parquet"}, description="Instrument reference data.")
def bronze_instruments(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    return _copy_tabular(
        context,
        share,
        warehouse,
        name="instruments",
        relpath="reference/instruments.parquet",
        reader="read_parquet('{path}')",
    )


@asset(
    group_name=GROUP,
    kinds={"duckdb", "csv"},
    description="Counterparties, landed from a loose CSV.",
)
def bronze_counterparties(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    return _copy_tabular(
        context,
        share,
        warehouse,
        name="counterparties",
        relpath="reference/counterparties.csv",
        reader="read_csv_auto('{path}', sample_size=-1)",
    )


# --------------------------------------------------------------------------
# email - the unstructured half
# --------------------------------------------------------------------------

EMAIL_COLUMNS = [
    ("message_id", "VARCHAR"),
    ("subject", "VARCHAR"),
    ("sender", "VARCHAR"),
    ("recipient", "VARCHAR"),
    ("sent_at", "TIMESTAMP"),
    ("body", "VARCHAR"),
    ("status", "VARCHAR"),
    ("error", "VARCHAR"),
    ("source_path", "VARCHAR"),
]


def _decode_body(msg: Any) -> tuple[str, str, str]:
    """Return (body, status, error). Never raises.

    A vendor export that declares base64 and then writes plain text is a real
    thing that happens; see docs/incidents/PLAYBOOK.md. Quarantining the row
    rather than failing the run keeps the other mails flowing and keeps the
    counts reconcilable.

    Note that ``get_payload(decode=True)`` is *not* enough to detect this:
    Python's email package silently discards characters that are not valid
    base64 and hands back whatever is left, so a corrupt body arrives looking
    like a short but successful decode. The declared encoding has to be checked
    and validated explicitly.
    """
    part = msg
    if msg.is_multipart():
        part = next((p for p in msg.walk() if p.get_content_type() == "text/plain"), None)
        if part is None:
            return "", "no_text_part", "multipart message with no text/plain part"

    encoding = (part.get("Content-Transfer-Encoding") or "").strip().lower()
    if encoding == "base64":
        raw = part.get_payload(decode=False)
        if not isinstance(raw, str):
            return "", "undecodable", "base64 part with a non-text payload"
        try:
            decoded = base64.b64decode("".join(raw.split()), validate=True)
        except (binascii.Error, ValueError) as exc:
            return "", "undecodable", f"{type(exc).__name__}: {exc}"
        return decoded.decode("utf-8", errors="replace"), "ok", ""

    try:
        payload = part.get_payload(decode=True)
    except (binascii.Error, ValueError) as exc:
        return "", "undecodable", f"{type(exc).__name__}: {exc}"
    if payload is None:
        return str(part.get_payload() or ""), "ok", ""
    return payload.decode("utf-8", errors="replace"), "ok", ""


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


@asset(
    group_name=GROUP,
    kinds={"python", "parquet"},
    description="Outlook/EML exports, parsed into rows.",
)
def bronze_emails(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    fs = share.fs
    rows: list[list[Any]] = []
    quarantined: list[str] = []

    for stat in fs.walk("mailbox", suffixes={".eml"}, max_depth=4):
        raw = fs.read_bytes(stat.relpath)
        msg = message_from_bytes(raw)
        body, status, error = _decode_body(msg)
        if status != "ok":
            quarantined.append(stat.relpath)
            context.log.warning("quarantined %s: %s", stat.relpath, error)
        rows.append(
            [
                msg.get("Message-ID") or stat.relpath,
                msg.get("Subject") or "",
                msg.get("From") or "",
                msg.get("To") or "",
                _parse_date(msg.get("Date")),
                body,
                status,
                error,
                stat.relpath,
            ]
        )

    target = warehouse.bronze_path("emails")
    written = write_rows(target, EMAIL_COLUMNS, rows)
    context.log.info("emails: %d rows, %d quarantined", written, len(quarantined))

    return MaterializeResult(
        metadata={
            "rows": written,
            "quarantined": len(quarantined),
            "quarantined_files": MetadataValue.json(quarantined),
            "bronze_path": MetadataValue.path(str(target)),
            "note": MetadataValue.md(
                "Rows with `status <> 'ok'` failed to decode and are kept so counts "
                "still reconcile. See `docs/incidents/PLAYBOOK.md`."
            ),
        }
    )


# --------------------------------------------------------------------------
# documents
# --------------------------------------------------------------------------

DOC_COLUMNS = [
    ("source_path", "VARCHAR"),
    ("pages", "INTEGER"),
    ("text", "VARCHAR"),
    ("bytes", "BIGINT"),
    ("status", "VARCHAR"),
    ("error", "VARCHAR"),
]

_WS = re.compile(r"[ \t]+")


@asset(group_name=GROUP, kinds={"python", "parquet"}, description="PDF reports, text extracted.")
def bronze_documents(
    context: AssetExecutionContext, share: SourceShare, warehouse: Warehouse
) -> MaterializeResult:
    from pypdf import PdfReader

    fs = share.fs
    rows: list[list[Any]] = []
    failed = 0

    for stat in fs.walk(suffixes={".pdf"}, max_depth=6):
        try:
            with fs.open_bytes(stat.relpath) as fh:
                reader = PdfReader(fh)
                text = "\n".join(page.extract_text() or "" for page in reader.pages)
            rows.append(
                [stat.relpath, len(reader.pages), _WS.sub(" ", text).strip(), stat.size, "ok", ""]
            )
        except Exception as exc:
            failed += 1
            context.log.warning("could not read %s: %s", stat.relpath, exc)
            rows.append([stat.relpath, 0, "", stat.size, "unreadable", str(exc)[:500]])

    target = warehouse.bronze_path("documents")
    written = write_rows(target, DOC_COLUMNS, rows)
    return MaterializeResult(
        metadata={
            "rows": written,
            "unreadable": failed,
            "bronze_path": MetadataValue.path(str(target)),
        }
    )


EXTRACT_ASSETS = [
    bronze_trades,
    bronze_positions,
    bronze_instruments,
    bronze_counterparties,
    bronze_emails,
    bronze_documents,
]
