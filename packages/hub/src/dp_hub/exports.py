"""Streaming exports in seven formats.

Carried over from ParquetHub, including the hand-written OOXML writer. That
writer exists so a locked-down box needs no ``openpyxl`` and no DuckDB excel
extension, and it produces a real .xlsx with a frozen bold header and
autofilter on. It is worth keeping.

Everything here streams through a temp file rather than buffering in memory:
a million rows holds the process around 70 MB resident.
"""

from __future__ import annotations

import csv
import json
import os
import re
import threading
import zipfile
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from dp_hub.catalog import Catalog
from dp_hub.query import describe_columns
from dp_hub.sqlguard import QueryRejected, check_query, jsonable, slug, strip_literals

__all__ = ["EXPORT_FORMATS", "build_export", "suggest_name"]

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# name -> (extension, mime, label, hint shown in the download menu)
EXPORT_FORMATS: dict[str, tuple[str, str, str, str]] = {
    "csv": ("csv", "text/csv; charset=utf-8", "CSV", "comma separated, opens in Excel"),
    "tsv": (
        "tsv",
        "text/tab-separated-values; charset=utf-8",
        "TSV",
        "tab separated, pastes into Excel",
    ),
    "xlsx": ("xlsx", XLSX_MIME, "Excel", "frozen header, filters on"),
    "parquet": (
        "parquet",
        "application/vnd.apache.parquet",
        "Parquet",
        "zstd, keeps types exactly",
    ),
    "json": ("json", "application/json; charset=utf-8", "JSON", "one array of objects"),
    "ndjson": ("ndjson", "application/x-ndjson; charset=utf-8", "NDJSON", "one object per line"),
    "md": ("md", "text/markdown; charset=utf-8", "Markdown", "pipe table for tickets"),
}

CHUNK = 10_000  # rows pulled from DuckDB at a time
XLSX_MAX_ROWS = 1_048_575  # Excel's own ceiling, minus the header
XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def limited(sql: str, limit: int) -> str:
    """Wrap a checked statement so an export can never run away.

    EXPLAIN is the one allowed statement DuckDB refuses to treat as a subquery,
    so wrapping it produced a parser error that pointed at the analyst's SQL
    when the fault was in ours. Its output is a handful of rows anyway, so it
    is left alone. DESCRIBE, SHOW, SUMMARIZE, VALUES, TABLE and FROM all wrap
    fine and keep their limit.
    """
    if not limit or _first_word(sql) == "explain":
        return sql
    return f"SELECT * FROM (\n{sql}\n) AS _export LIMIT {int(limit)}"


def _first_word(sql: str) -> str:
    match = re.search(r"[a-zA-Z_][a-zA-Z0-9_]*", strip_literals(sql))
    return match.group(0).lower() if match else ""


def suggest_name(sql: str) -> str:
    """Name the file after the first table the query reads, if there is one."""
    match = re.search(
        r"\bfrom\s+([a-zA-Z_][\w$]*(?:\.[a-zA-Z_][\w$]*)?)", strip_literals(sql), re.I
    )
    stem = slug(match.group(1).replace(".", "_")) if match else "query"
    return f"{stem}-{datetime.now():%Y%m%d-%H%M}"


def xml_escape(text: str) -> str:
    text = XML_BAD.sub("", text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def col_letter(index: int) -> str:
    """1 -> A, 27 -> AA."""
    out = ""
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


# --------------------------------------------------------------------------
# xlsx
# --------------------------------------------------------------------------

_XLSX_PARTS = {
    "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    "</Types>",
    "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>",
    "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<sheets><sheet name="query" sheetId="1" r:id="rId1"/></sheets></workbook>',
    "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    "</Relationships>",
    "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>",
}


def write_xlsx(
    path: str, columns: list[dict[str, Any]], batches: Iterable[list[tuple]], workdir: str
) -> int:
    """Write a real .xlsx with no third-party library. Returns rows written."""
    sheet_path = os.path.join(workdir, "sheet1.xml")
    written = 0
    with open(sheet_path, "w", encoding="utf-8") as sheet:
        widths = "".join(
            f'<col min="{i}" max="{i}" width="{min(max(len(c["name"]) + 4, 11), 42)}" customWidth="1"/>'
            for i, c in enumerate(columns, 1)
        )
        sheet.write(
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView tabSelected="1" workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            "</sheetView></sheetViews>"
            '<sheetFormatPr defaultRowHeight="15"/>'
            f"<cols>{widths}</cols><sheetData>"
        )
        head = "".join(
            f'<c r="{col_letter(i)}1" s="1" t="inlineStr"><is><t xml:space="preserve">'
            f"{xml_escape(c['name'])}</t></is></c>"
            for i, c in enumerate(columns, 1)
        )
        sheet.write(f'<row r="1">{head}</row>')

        for batch in batches:
            for row in batch:
                if written >= XLSX_MAX_ROWS:
                    break
                written += 1
                cells = []
                for i, value in enumerate(row, 1):
                    if value is None:
                        continue
                    ref = f"{col_letter(i)}{written + 1}"
                    if isinstance(value, bool):
                        cells.append(f'<c r="{ref}" t="b"><v>{int(value)}</v></c>')
                    elif isinstance(value, (int, float, Decimal)):
                        num = float(value)
                        if num != num or abs(num) == float("inf"):
                            continue
                        cells.append(f'<c r="{ref}"><v>{value}</v></c>')
                    else:
                        text = xml_escape(str(jsonable(value)))
                        cells.append(
                            f'<c r="{ref}" t="inlineStr"><is>'
                            f'<t xml:space="preserve">{text}</t></is></c>'
                        )
                sheet.write(f'<row r="{written + 1}">{"".join(cells)}</row>')
            if written >= XLSX_MAX_ROWS:
                break

        last = col_letter(max(len(columns), 1))
        sheet.write(f'</sheetData><autoFilter ref="A1:{last}{written + 1}"/></worksheet>')

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in _XLSX_PARTS.items():
            zf.writestr(name, content)
        zf.write(sheet_path, "xl/worksheets/sheet1.xml")
    os.remove(sheet_path)
    return written


# --------------------------------------------------------------------------
# text formats
# --------------------------------------------------------------------------


def _md_escape(value: Any) -> str:
    """Flatten a value onto one Markdown table cell.

    A bare carriage return splits the row in renderers that treat CR as a
    break, so it is collapsed the same way a newline is.
    """
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def write_text(
    path: str, fmt: str, columns: list[dict[str, Any]], batches: Iterable[list[tuple]]
) -> int:
    names = [c["name"] for c in columns]
    written = 0
    # utf-8-sig so Excel gets the encoding right on a double-click.
    encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
    with open(path, "w", encoding=encoding, newline="") as out:
        if fmt in ("csv", "tsv"):
            writer = csv.writer(out, delimiter="," if fmt == "csv" else "\t", lineterminator="\n")
            writer.writerow(names)
            for batch in batches:
                writer.writerows([[jsonable(v) for v in row] for row in batch])
                written += len(batch)
        elif fmt == "ndjson":
            for batch in batches:
                for row in batch:
                    out.write(
                        json.dumps(
                            dict(zip(names, (jsonable(v) for v in row), strict=True)),
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                written += len(batch)
        elif fmt == "json":
            out.write("[")
            for batch in batches:
                for row in batch:
                    if written:
                        out.write(",")
                    out.write(
                        "\n  "
                        + json.dumps(
                            dict(zip(names, (jsonable(v) for v in row), strict=True)),
                            ensure_ascii=False,
                        )
                    )
                    written += 1
            out.write("\n]\n" if written else "]\n")
        elif fmt == "md":
            out.write("| " + " | ".join(_md_escape(n) for n in names) + " |\n")
            out.write(
                "| "
                + " | ".join("---:" if c["family"] == "num" else "---" for c in columns)
                + " |\n"
            )
            for batch in batches:
                for row in batch:
                    cells = (jsonable(v) for v in row)
                    out.write(
                        "| "
                        + " | ".join("" if v is None else _md_escape(v) for v in cells)
                        + " |\n"
                    )
                written += len(batch)
    return written


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------


def build_export(
    cat: Catalog, sql: str, fmt: str, limit: int, timeout: float, workdir: str | Path
) -> tuple[str, int]:
    """Run the query and write it to a file in *workdir*. Returns (path, rows)."""
    if fmt not in EXPORT_FORMATS:
        raise QueryRejected(
            f"'{fmt}' is not a format this console writes. Choose one of: "
            + ", ".join(EXPORT_FORMATS)
        )
    sql = check_query(sql)
    ext = EXPORT_FORMATS[fmt][0]
    path = os.path.join(str(workdir), f"export.{ext}")
    cur = cat.reader()
    timer = threading.Timer(timeout, cur.interrupt)
    try:
        timer.start()
        if fmt == "parquet":
            # DuckDB writes this one itself, straight to the temp dir. This is
            # the single place COPY is allowed, and the destination is always a
            # server-side scratch path the analyst never names.
            target = path.replace("'", "''")
            cur.execute(
                f"COPY ({limited(sql, limit)}) TO '{target}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            rows = int(cur.execute(f"SELECT count(*) FROM read_parquet('{target}')").fetchone()[0])
            return path, rows

        cur.execute(limited(sql, limit))
        columns = describe_columns(cur)

        def batches() -> Iterator[list[tuple]]:
            while True:
                batch = cur.fetchmany(CHUNK)
                if not batch:
                    return
                yield batch

        if fmt == "xlsx":
            rows = write_xlsx(path, columns, batches(), str(workdir))
        else:
            rows = write_text(path, fmt, columns, batches())
        return path, rows
    except duckdb.InterruptException:
        raise QueryRejected(
            f"Export stopped after {timeout:g}s. Narrow the query and try again."
        ) from None
    finally:
        timer.cancel()
        cur.close()
