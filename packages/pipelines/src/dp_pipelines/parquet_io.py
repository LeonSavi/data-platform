"""Writing bronze Parquet without dragging in pyarrow.

DuckDB is already a dependency and writes Parquet natively, so a small
CREATE TABLE / INSERT / COPY dance covers everything the extract assets need.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import duckdb

__all__ = ["write_rows"]


def write_rows(
    path: Path, columns: Sequence[tuple[str, str]], rows: Sequence[Sequence[Any]]
) -> int:
    """Write *rows* to *path* as zstd Parquet. Returns the row count.

    Written to a temp file and moved into place, so a reader never sees a
    half-written Parquet file - the hub may be scanning this folder at any time.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.building")
    ddl = ", ".join(f'"{name}" {sql_type}' for name, sql_type in columns)
    placeholders = ", ".join("?" for _ in columns)

    con = duckdb.connect()
    try:
        con.execute(f"CREATE TABLE t ({ddl})")
        if rows:
            con.executemany(f"INSERT INTO t VALUES ({placeholders})", [list(r) for r in rows])
        con.execute(
            f"COPY (SELECT * FROM t) TO '{str(tmp).replace(chr(39), chr(39) * 2)}' "
            f"(FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        con.close()
    tmp.replace(path)
    return len(rows)
