"""The statement guard and value coercion.

Layer 4 of the read-only defence, carried over from ParquetHub unchanged
because it is correct and tested. The important trick is that string literals
and comments are blanked *before* keywords are checked, so
``SELECT 'drop table'`` is fine while ``SELECT 1; DROP TABLE x`` is not.

Do not "improve" this by reaching for a SQL parser. The blunt allow-list is
the point: anything it does not understand, it refuses.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from datetime import time as dtime
from decimal import Decimal
from typing import Any
from uuid import UUID

__all__ = [
    "ALLOWED_START",
    "BANNED",
    "IDENT_OK",
    "MAX_JSON_DEPTH",
    "QueryRejected",
    "check_query",
    "jsonable",
    "mask_literals",
    "quote",
    "slug",
    "strip_literals",
    "type_family",
]

IDENT_OK = re.compile(r"^[a-z_][a-z0-9_]*$")

BANNED = {
    "attach",
    "detach",
    "copy",
    "install",
    "load",
    "export",
    "import",
    "create",
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "truncate",
    "call",
    "pragma",
    "checkpoint",
    "vacuum",
    "grant",
    "revoke",
    "reset",
    "set",
}
ALLOWED_START = {
    "select",
    "with",
    "from",
    "describe",
    "show",
    "explain",
    "summarize",
    "values",
    "table",
}


class QueryRejected(Exception):
    """A query was refused, with a message the analyst can act on."""


def slug(name: str) -> str:
    """Turn a file or folder name into a safe SQL identifier."""
    out = re.sub(r"[^0-9a-zA-Z_]+", "_", name).strip("_").lower()
    if not out:
        out = "unnamed"
    if out[0].isdigit():
        out = "t_" + out
    return out


def quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def strip_literals(sql: str) -> str:
    """Blank out strings and comments so keyword checks can't be smuggled past."""
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            quote_ch = ch
            i += 1
            while i < n:
                if sql[i] == quote_ch:
                    if i + 1 < n and sql[i + 1] == quote_ch:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
        elif sql.startswith("--", i):
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def check_query(sql: str) -> str:
    """Allow one read-only statement. Raise QueryRejected with a fixable message."""
    if not sql or not sql.strip():
        raise QueryRejected("Write a query first.")
    bare = strip_literals(sql)
    statements = [s for s in bare.split(";") if s.strip()]
    if len(statements) > 1:
        raise QueryRejected("One statement at a time. Remove the extra semicolon.")
    words = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", bare.lower())
    if not words:
        raise QueryRejected("Write a query first.")
    if words[0] not in ALLOWED_START:
        raise QueryRejected(
            f"'{words[0].upper()}' is not allowed here. This console reads data - "
            f"start with SELECT, WITH, DESCRIBE or SHOW."
        )
    hit = BANNED.intersection(words)
    if hit:
        raise QueryRejected(
            f"'{sorted(hit)[0].upper()}' is not allowed here. This console reads data; "
            f"it never writes files or tables."
        )
    return sql.strip().rstrip(";")


# DuckDB will happily return a list nested hundreds deep. jsonable() recurses
# once per level, so without a cap a contrived value raises RecursionError -
# which escapes as a plain-text 500 the frontend cannot parse.
MAX_JSON_DEPTH = 60


def jsonable(value: Any, _depth: int = 0) -> Any:
    """Coerce a DuckDB value into something json.dumps will accept."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, (datetime, date, dtime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple, dict)):
        if _depth >= MAX_JSON_DEPTH:
            return f"<nested deeper than {MAX_JSON_DEPTH} levels>"
        if isinstance(value, dict):
            return {str(k): jsonable(v, _depth + 1) for k, v in value.items()}
        return [jsonable(v, _depth + 1) for v in value]
    return str(value)


NUMERIC = ("INT", "DEC", "DOUBLE", "FLOAT", "REAL", "HUGEINT", "NUMERIC", "BIGINT", "UBIG")
TEMPORAL = ("DATE", "TIME", "INTERVAL")


def type_family(t: str) -> str:
    """Coarse bucket used for column colouring and numeric right-alignment."""
    u = t.upper()
    if u.endswith("[]") or u.startswith(("STRUCT", "MAP", "LIST", "UNION", "BLOB", "JSON")):
        return "other"
    if u.startswith("BOOL"):
        return "bool"
    if any(u.startswith(p) for p in TEMPORAL):
        return "time"
    if any(p in u for p in NUMERIC):
        return "num"
    if u.startswith(("VARCHAR", "STRING", "UUID")):
        return "txt"
    return "other"


def mask_literals(sql: str) -> str:
    """Like :func:`strip_literals`, but the result is the *same length*.

    ``strip_literals`` collapses each literal to a single space, which is fine
    for keyword checks but loses the character offsets. Rewriting identifiers
    in place (see :mod:`dp_hub.promote`) needs to know which positions are code
    and which are inside a string or comment, so this variant blanks them
    one-for-one and every index still lines up with the original.
    """
    out = list(sql)
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            quote_ch = ch
            start = i
            i += 1
            while i < n:
                if sql[i] == quote_ch:
                    if i + 1 < n and sql[i + 1] == quote_ch:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            for j in range(start, min(i, n)):
                out[j] = " "
        elif sql.startswith("--", i):
            start = i
            while i < n and sql[i] != "\n":
                i += 1
            for j in range(start, i):
                out[j] = " "
        elif sql.startswith("/*", i):
            start = i
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            for j in range(start, min(i, n)):
                out[j] = " "
        else:
            i += 1
    return "".join(out)
