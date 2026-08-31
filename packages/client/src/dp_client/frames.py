"""Turning the Parquet the hub streams into whatever the caller wants.

Parquet is the transport because it is the only export format that preserves
types exactly - a ``DECIMAL(18,4)`` arrives as a ``DECIMAL(18,4)`` rather than
a float that is nearly right. That fidelity is the whole reason ``Hub.sql()``
uses the export endpoint rather than the JSON one.

pandas and pyarrow are always available; polars and duckdb are extras, so the
error when one is missing has to say how to get it.
"""

from __future__ import annotations

import io
from typing import Any

__all__ = ["INTO", "convert"]

INTO = ("pandas", "polars", "arrow", "duckdb", "rows")


def _missing(name: str, extra: str) -> Any:
    raise ImportError(
        f"{name} is not installed. Install it with:  pip install 'data-platform-client[{extra}]'"
    )


def convert(parquet: bytes, into: str = "pandas") -> Any:
    """Decode *parquet* into the requested representation."""
    into = (into or "pandas").lower()
    if into not in INTO:
        raise ValueError(f"into must be one of {', '.join(INTO)}, not {into!r}")

    buffer = io.BytesIO(parquet)

    if into == "pandas":
        import pandas as pd

        return pd.read_parquet(buffer)

    if into == "arrow":
        import pyarrow.parquet as pq

        return pq.read_table(buffer)

    if into == "polars":
        try:
            import polars as pl
        except ImportError:
            return _missing("polars", "polars")
        return pl.read_parquet(buffer)

    if into == "duckdb":
        try:
            import duckdb
        except ImportError:
            return _missing("duckdb", "duckdb")
        import pyarrow.parquet as pq

        # Hand DuckDB the Arrow table directly - no temp file, and the relation
        # stays lazy so the caller can keep composing SQL on top of it.
        table = pq.read_table(buffer)
        return duckdb.from_arrow(table)

    import pyarrow.parquet as pq

    return pq.read_table(buffer).to_pylist()
