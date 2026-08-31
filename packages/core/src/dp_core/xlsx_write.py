"""A minimal .xlsx writer, used only to generate the synthetic sample tree.

The real share holds operational workbooks, so the sample tree needs one too -
otherwise the agenda parser has nothing to be tested against, and AGENTS.md
rule 2 says the public repo may only ever be exercised against synthetic data.

Nothing else in the codebase can write .xlsx from here. ``dp_hub.exports`` has a
hand-rolled OOXML writer, but it lives in ``dp-hub``, which ``dp-core`` must not
depend on, and it is carried-over ParquetHub code that is deliberately left
alone. This is the small, separate, seed-only counterpart: it buffers in memory
and takes a list of rows, where that one streams a cursor and is tuned for a
million of them.

Deliberately supports only what the seed needs: several sheets, inline strings,
numbers, booleans, blanks, and real date cells. Real date cells matter - a
workbook where every value is text would not exercise the mixed-type path the
parser has to survive, because Excel stores a typed date as a number and a
typed-in ``TBA`` as a string *in the same column*.
"""

from __future__ import annotations

import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

__all__ = ["write_workbook"]

# Excel counts days from 1899-12-30: 1900 is treated as a leap year for
# compatibility with Lotus 1-2-3, and the epoch absorbs the off-by-one.
_EXCEL_EPOCH = date(1899, 12, 30)

# Style 1 in cellXfs below. Style 0 is General.
_DATE_STYLE = 1

_CONTENT_TYPES_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.spreadsheetml.styles+xml"/>'
)

_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'
)

# One custom number format so a date cell renders the way the source workbook
# does. The parser must not depend on this - it reads the serial, not the mask -
# but a human opening the sample file should see what they expect.
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/></numFmts>'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border/></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
    "</cellStyleXfs>"
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    "</cellXfs></styleSheet>"
)


def _escape(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def _column_letter(index: int) -> str:
    """1 -> A, 27 -> AA."""
    letters = ""
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _cell(ref: str, value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    if isinstance(value, datetime):
        serial = (value.date() - _EXCEL_EPOCH).days + (
            value.hour * 3600 + value.minute * 60 + value.second
        ) / 86400
        return f'<c r="{ref}" s="{_DATE_STYLE}"><v>{serial:.10g}</v></c>'
    if isinstance(value, date):
        return f'<c r="{ref}" s="{_DATE_STYLE}"><v>{(value - _EXCEL_EPOCH).days}</v></c>'
    if isinstance(value, int | float):
        return f'<c r="{ref}"><v>{value}</v></c>'
    # xml:space matters: the agenda has trailing spaces in the Products column,
    # and a parser that has to cope with them should be given them.
    return (
        f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_escape(str(value))}</t></is></c>'
    )


def _sheet_xml(rows: list[list[Any]]) -> str:
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
    ]
    for row_number, row in enumerate(rows, start=1):
        cells = "".join(
            _cell(f"{_column_letter(i)}{row_number}", value) for i, value in enumerate(row, start=1)
        )
        parts.append(f'<row r="{row_number}">{cells}</row>')
    parts.append("</sheetData></worksheet>")
    return "".join(parts)


def write_workbook(path: Path, sheets: list[tuple[str, list[list[Any]]]]) -> Path:
    """Write *sheets* as ``[(name, rows), ...]`` to an .xlsx at *path*.

    Cell values may be ``str``, ``int``, ``float``, ``bool``, ``date``,
    ``datetime`` or ``None``. Anything else is written as its ``str()``.
    """
    if not sheets:
        raise ValueError("a workbook needs at least one sheet")

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    content_types = [_CONTENT_TYPES_HEAD]
    workbook_sheets = []
    workbook_rels = []
    for i, (name, _) in enumerate(sheets, start=1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            f'ContentType="application/vnd.openxmlformats-officedocument.'
            f'spreadsheetml.worksheet+xml"/>'
        )
        workbook_sheets.append(f'<sheet name="{_escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        workbook_rels.append(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
            f'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        )
    content_types.append("</Types>")

    style_rel_id = len(sheets) + 1
    workbook_rels.append(
        f'<Relationship Id="rId{style_rel_id}" Type="http://schemas.openxmlformats.org/'
        f'officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )

    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{''.join(workbook_sheets)}</sheets></workbook>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(workbook_rels)}</Relationships>"
    )

    # ZIP_STORED with a fixed date_time so the sample tree stays byte-stable
    # across runs, like everything else seed.py produces.
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:

        def add(name: str, content: str) -> None:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, content)

        add("[Content_Types].xml", "".join(content_types))
        add("_rels/.rels", _ROOT_RELS)
        add("xl/workbook.xml", workbook)
        add("xl/_rels/workbook.xml.rels", rels)
        add("xl/styles.xml", _STYLES)
        for i, (_, rows) in enumerate(sheets, start=1):
            add(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows))

    return path
