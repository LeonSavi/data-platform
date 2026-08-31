"""Running a checked statement and shaping the result for the grid."""

from __future__ import annotations

import threading
import time
from typing import Any

import duckdb

from dp_hub.catalog import Catalog
from dp_hub.sqlguard import QueryRejected, check_query, jsonable, type_family

__all__ = ["describe_columns", "run_query"]


def describe_columns(cur: duckdb.DuckDBPyConnection) -> list[dict[str, str]]:
    return [
        {"name": d[0], "type": str(d[1]), "family": type_family(str(d[1]))}
        for d in cur.description or []
    ]


def run_query(cat: Catalog, sql: str, limit: int, timeout: float) -> dict[str, Any]:
    """Execute one read-only statement, cancelling it if it overruns.

    Fetches ``limit + 1`` rows so the caller can tell "exactly limit rows" from
    "there was more", which is what the grid's truncation notice depends on.
    """
    sql = check_query(sql)
    cur = cat.reader()
    timer = threading.Timer(timeout, cur.interrupt)
    started = time.perf_counter()
    try:
        timer.start()
        cur.execute(sql)
        columns = describe_columns(cur)
        raw = cur.fetchmany(limit + 1) if limit else cur.fetchall()
    except duckdb.InterruptException:
        raise QueryRejected(
            f"Query stopped after {timeout:g}s. Add a WHERE clause or a smaller LIMIT."
        ) from None
    finally:
        timer.cancel()
        cur.close()
    elapsed = (time.perf_counter() - started) * 1000
    truncated = bool(limit) and len(raw) > limit
    rows = raw[:limit] if truncated else raw
    return {
        "columns": columns,
        "rows": [[jsonable(v) for v in row] for row in rows],
        "row_count": len(rows),
        "truncated": truncated,
        "elapsed_ms": round(elapsed, 1),
    }
