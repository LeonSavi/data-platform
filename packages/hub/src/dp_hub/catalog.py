"""Scan folders of files and expose them as SQL.

Carried over from ParquetHub with one extension: it scans **several named
roots** instead of one. Each root becomes a schema, and nested folders flatten
into the table name, which gives the three medallion tiers a predictable shape:

    source/finance/trades/dt=2026-08-01/  ->  source.finance_trades
    source/reference/instruments.parquet  ->  source.reference_instruments
    bronze/email/messages.parquet         ->  bronze.email_messages
    gold/daily_nav.parquet                ->  gold.daily_nav

The catalog itself is a DuckDB database of *views* over those paths, rebuilt
from scratch on every scan and opened ``read_only=True`` for querying. No data
is copied into it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from dp_hub.sqlguard import quote, slug, type_family

log = logging.getLogger("dp_hub.catalog")

__all__ = ["Catalog", "RegisterHook", "Root", "is_dataset_dir"]

# Returns (extra tables to list, problems encountered).
RegisterHook = Callable[
    ["duckdb.DuckDBPyConnection"], tuple[list[dict[str, Any]], list[dict[str, str]]]
]

PARQUET_SUFFIXES = {".parquet", ".pq"}
CSV_SUFFIXES = {".csv", ".tsv"}
DATASET_MARKERS = {"_SUCCESS", "_metadata", "_common_metadata", "_delta_log"}
HIVE_DIR = re.compile(r"^[^=/]+=[^=/]*$")
PART_FILE = re.compile(r"^(part|chunk|data)[-_.]", re.I)


@dataclass(frozen=True)
class Root:
    """One scanned tree, and the schema its contents land in."""

    name: str
    path: Path
    description: str = ""

    @property
    def schema(self) -> str:
        return slug(self.name)


def is_dataset_dir(path: Path) -> bool:
    """A directory that should be read as one table rather than browsed further."""
    if path.suffix.lower() in PARQUET_SUFFIXES:
        return True
    try:
        children = list(path.iterdir())
    except OSError:
        return False
    for child in children:
        if child.name in DATASET_MARKERS:
            return True
        if child.is_dir() and HIVE_DIR.match(child.name):
            return True
    parquet_files = [c for c in children if c.is_file() and c.suffix.lower() in PARQUET_SUFFIXES]
    return len(parquet_files) > 1 and all(PART_FILE.match(c.name) for c in parquet_files)


def _close_when_idle(connection: duckdb.DuckDBPyConnection | None, path: str | None = None) -> None:
    """Close a retired connection, and delete its file, off the request path.

    ``close()`` waits for every cursor opened from the connection to finish, so
    it must never run while holding a lock that queries need to acquire. Once it
    returns, nothing can be reading that generation any more and the file goes.
    """
    if connection is None:
        return

    def drain() -> None:
        try:
            connection.close()
        except Exception:
            log.debug("retired catalog connection did not close cleanly", exc_info=True)
        if path:
            for leftover in (Path(path), Path(path + ".wal")):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    log.debug("could not remove retired catalog %s", leftover)

    threading.Thread(target=drain, name="catalog-retire", daemon=True).start()


class Catalog:
    """Keeps a DuckDB database of views over one or more folder trees."""

    def __init__(
        self,
        roots: list[Root],
        state_dir: Path,
        *,
        include_csv: bool = False,
        max_depth: int = 4,
        on_register: RegisterHook | None = None,
    ) -> None:
        # Called with the still-writable connection at the end of a rebuild, so
        # user-defined views can be layered on top of the file-backed tables.
        # It returns (tables, problems) rather than raising: one broken view
        # must not take the whole catalog down, and the views it did create have
        # to appear in the catalog listing like anything else.
        self.on_register = on_register
        self.roots = [Root(r.name, r.path.resolve(), r.description) for r in roots]
        self.state_dir = Path(state_dir)
        self.include_csv = include_csv
        self.max_depth = max_depth
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Each rebuild writes a NEW file rather than replacing one in place.
        # DuckDB keeps an in-process cache of database instances keyed by path,
        # so re-opening the same path while the previous connection is still
        # draining hands back the OLD database - the catalog would list the new
        # tables while queries still saw the previous generation. Distinct
        # filenames sidestep the cache entirely.
        self._generation = 0
        self.db_path = str(self._generation_path(0))
        self._sweep_stale_generations()
        self.tables: list[dict[str, Any]] = []
        self.errors: list[dict[str, str]] = []
        self.scanned_at: float = 0.0
        # _state_lock is held only for the microseconds it takes to swap a
        # connection or read metadata. _scan_lock serialises whole rebuilds.
        # Keeping them apart is what stops a rescan freezing the console -
        # see the note in refresh().
        self._state_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._reader: duckdb.DuckDBPyConnection | None = None

    # -- discovery ---------------------------------------------------------

    def _suffixes(self) -> set[str]:
        return PARQUET_SUFFIXES | CSV_SUFFIXES if self.include_csv else set(PARQUET_SUFFIXES)

    def _sources(self) -> list[tuple[Root, str, Path, str]]:
        """Yield (root, table_name, path, kind) for everything worth registering."""
        return self._sources_into(self.errors)

    def _sources_into(self, errors: list[dict[str, str]]) -> list[tuple[Root, str, Path, str]]:
        found: list[tuple[Root, str, Path, str]] = []
        suffixes = self._suffixes()

        def kind_of(entry: Path) -> str:
            return "csv" if entry.suffix.lower() in CSV_SUFFIXES else "file"

        def walk(root: Root, folder: Path, depth: int, prefix: str) -> None:
            if depth > self.max_depth:
                return
            try:
                entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
            except OSError as exc:
                errors.append({"where": str(folder), "message": str(exc)})
                return
            for entry in entries:
                if entry.name.startswith((".", "~$")) or entry.name in DATASET_MARKERS:
                    continue
                if entry.is_dir():
                    if is_dataset_dir(entry):
                        found.append((root, prefix + slug(entry.stem), entry, "dataset"))
                    else:
                        walk(root, entry, depth + 1, prefix + slug(entry.name) + "_")
                elif entry.suffix.lower() in suffixes:
                    found.append((root, prefix + slug(entry.stem), entry, kind_of(entry)))

        for root in self.roots:
            if not root.path.is_dir():
                errors.append(
                    {"where": str(root.path), "message": f"root '{root.name}' is not a directory"}
                )
                continue
            walk(root, root.path, 1, "")
        return found

    # -- registration ------------------------------------------------------

    @staticmethod
    def _reader_expr(path: Path, kind: str) -> str:
        p = str(path).replace("'", "''")
        if kind == "csv":
            return f"read_csv_auto('{p}', sample_size=-1)"
        if kind == "dataset":
            return (
                f"read_parquet('{p}/**/*.parquet', union_by_name=true, "
                f"hive_partitioning=1, filename=false)"
            )
        return f"read_parquet('{p}', union_by_name=true)"

    @staticmethod
    def _size_of(path: Path) -> int:
        if path.is_file():
            return path.stat().st_size
        total = 0
        for root, _dirs, files in os.walk(path):
            for f in files:
                with contextlib.suppress(OSError):
                    total += os.path.getsize(os.path.join(root, f))
        return total

    def refresh(self) -> None:
        """Rebuild the catalog database from scratch.

        The build happens in a temporary file with no lock held, so queries keep
        running throughout. Only the swap at the end takes a lock, and it takes
        it for microseconds.

        The previous connection is **not** closed while a lock is held.
        ``DuckDBPyConnection.close()`` blocks until every cursor opened from it
        has finished, so closing it inline would park a rescan - and every
        subsequent query, which needs the same lock - behind the longest
        in-flight query. That is how one click on "rescan folder" used to freeze
        the whole console for up to the query timeout, defeat the timeout's own
        cancellation, and kill in-flight exports with "No open result set".

        So instead: swap in a new connection, hand the old one to a background
        thread, and let it drain on its own. Queries already running finish
        against the old file, which stays alive on its original inode because
        the replacement is done with os.replace() rather than delete-then-move.
        """
        with self._scan_lock:
            errors: list[dict[str, str]] = []
            sources = self._sources_into(errors)

            generation = self._generation + 1
            build_path = self._generation_path(generation)
            for leftover in (build_path, Path(str(build_path) + ".wal")):
                if leftover.exists():
                    leftover.unlink()

            con = duckdb.connect(str(build_path))
            tables: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            try:
                con.execute("SET enable_progress_bar=false")
                for root, table, path, kind in sources:
                    schema = root.schema
                    key = (schema, table)
                    n = 2
                    while key in seen:
                        key = (schema, f"{table}_{n}")
                        n += 1
                    seen.add(key)
                    schema, table = key
                    expr = self._reader_expr(path, kind)
                    try:
                        con.execute(f"CREATE SCHEMA IF NOT EXISTS {quote(schema)}")
                        con.execute(
                            f"CREATE OR REPLACE VIEW {quote(schema)}.{quote(table)} "
                            f"AS SELECT * FROM {expr}"
                        )
                        cols = con.execute(
                            f"DESCRIBE SELECT * FROM {quote(schema)}.{quote(table)}"
                        ).fetchall()
                        rows = con.execute(
                            f"SELECT count(*) FROM {quote(schema)}.{quote(table)}"
                        ).fetchone()[0]
                    except Exception as exc:
                        errors.append({"where": str(path), "message": str(exc)})
                        continue
                    tables.append(
                        {
                            "root": root.name,
                            "schema": schema,
                            "table": table,
                            "fqn": f"{schema}.{table}",
                            "kind": kind,
                            "path": str(path),
                            "relpath": str(path.relative_to(root.path)),
                            "bytes": self._size_of(path),
                            "rows": int(rows),
                            "columns": [
                                {"name": c[0], "type": c[1], "family": type_family(c[1])}
                                for c in cols
                            ],
                        }
                    )
                if self.on_register is not None:
                    extra_tables, extra_errors = self.on_register(con)
                    tables.extend(extra_tables)
                    errors.extend(extra_errors)
            finally:
                con.close()

            fresh = duckdb.connect(str(build_path), read_only=True)

            with self._state_lock:
                retired = self._reader
                retired_path = self.db_path
                self._reader = fresh
                self._generation = generation
                self.db_path = str(build_path)
                self.tables = sorted(tables, key=lambda t: (t["schema"], t["table"]))
                self.errors = errors
                self.scanned_at = time.time()

        # Queries already in flight keep reading the retired generation; it is
        # closed and deleted once the last of them finishes.
        _close_when_idle(retired, retired_path)
        log.info("catalog: %d tables, %d problems", len(self.tables), len(self.errors))

    # -- reading -----------------------------------------------------------

    def _generation_path(self, generation: int) -> Path:
        return self.state_dir / f"catalog-{generation}.duckdb"

    def _sweep_stale_generations(self, keep: str | None = None) -> None:
        """Remove catalog files left behind by a previous process.

        Also clears ``catalog.duckdb``, the single fixed filename used before
        rebuilds became generation-numbered, so an upgrade does not leave an
        orphan sitting in the state directory forever.
        """
        stale = [*self.state_dir.glob("catalog-*.duckdb*"), *self.state_dir.glob("catalog.duckdb*")]
        for path in stale:
            if keep is not None and str(path).startswith(keep):
                continue
            try:
                path.unlink()
            except OSError:  # pragma: no cover - another process may hold it
                log.debug("could not remove stale catalog %s", path)

    def reader(self) -> duckdb.DuckDBPyConnection:
        """A read-only handle on the catalog. DDL and DML fail at the engine.

        The cursor belongs to whichever connection is current when it is handed
        out. If a rescan swaps the connection a moment later, this cursor keeps
        reading the old file quite happily until it is done.
        """
        with self._state_lock:
            if self._reader is None:
                self._reader = duckdb.connect(self.db_path, read_only=True)
            return self._reader.cursor()

    def close(self) -> None:
        with self._state_lock:
            retired, self._reader = self._reader, None
            path = self.db_path
        if retired is not None:
            retired.close()
        self._sweep_stale_generations(keep=None)
        del path

    def as_json(self) -> dict[str, Any]:
        schemas: dict[str, list[dict[str, Any]]] = {}
        for t in self.tables:
            schemas.setdefault(t["schema"], []).append(t)
        return {
            "roots": [
                {
                    "name": r.name,
                    "schema": r.schema,
                    "path": str(r.path),
                    "description": r.description,
                    "present": r.path.is_dir(),
                }
                for r in self.roots
            ],
            "scanned_at": self.scanned_at,
            "table_count": len(self.tables),
            "row_count": sum(t["rows"] for t in self.tables),
            "byte_count": sum(t["bytes"] for t in self.tables),
            "schemas": [{"name": name, "tables": tabs} for name, tabs in sorted(schemas.items())],
            "errors": self.errors,
        }

    def ddl_summary(self, max_cols: int = 60) -> str:
        """Compact schema description for the assistant prompt. Names and types only."""
        lines = []
        for t in self.tables:
            cols = t["columns"][:max_cols]
            body = ", ".join(f"{c['name']} {c['type']}" for c in cols)
            if len(t["columns"]) > max_cols:
                body += f", ... (+{len(t['columns']) - max_cols} more)"
            lines.append(f"{t['fqn']} ({t['rows']:,} rows): {body}")
        return "\n".join(lines)
