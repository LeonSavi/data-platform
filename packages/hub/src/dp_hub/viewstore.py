"""User-created views, and why they are views and not tables.

A view is stored SQL. It copies no data, costs no storage, cannot go stale, and
- most importantly for a shared division-wide tool - it creates no new place
where company data lives. A table would do all four of those things wrong.

So the division gets to save named queries into allocated schemas, and that is
all they get. There is no code path here that materialises anything.

The stored SQL still has to pass ``check_query`` before it is written to disk
*and* again when it is registered, so a view can only ever contain one
read-only SELECT. The console's query endpoint is untouched by any of this - it
never gained the ability to write.

## On-disk format

One ``.sql`` file per view, under ``<work>/views/<schema>/<name>.sql``, with
metadata in leading comment lines:

    -- owner: leonardo
    -- description: Q1 trade summary by venue
    SELECT ...

Plain SQL, so it is greppable, diffable, reviewable in a pull request, and can
be handed to dbt with the comments left in place.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from dp_hub.sqlguard import IDENT_OK, QueryRejected, check_query, quote, type_family

__all__ = ["StoredView", "ViewStore", "ViewStoreError"]

_META_LINE = re.compile(r"^--\s*([a-z][a-z0-9_-]*)\s*:\s*(.*)$", re.I)
_MAX_SQL_BYTES = 256 * 1024


class ViewStoreError(QueryRejected):
    """Refused a view operation, with a message the analyst can act on."""


@dataclass
class StoredView:
    schema: str
    name: str
    sql: str
    owner: str = ""
    description: str = ""
    updated_at: float = 0.0
    error: str | None = field(default=None, compare=False)

    @property
    def fqn(self) -> str:
        return f"{self.schema}.{self.name}"

    def to_sql_file(self) -> str:
        head = [f"-- owner: {self.owner}"]
        if self.description:
            head.append(f"-- description: {self.description}")
        head.append(f"-- updated: {datetime.now(UTC).isoformat(timespec='seconds')}")
        return "\n".join(head) + "\n" + self.sql.strip() + "\n"

    def as_json(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "name": self.name,
            "fqn": self.fqn,
            "sql": self.sql,
            "owner": self.owner,
            "description": self.description,
            "updated_at": self.updated_at,
            "error": self.error,
        }


def _validate_ident(value: str, what: str) -> str:
    value = (value or "").strip().lower()
    if not IDENT_OK.match(value):
        raise ViewStoreError(
            f"'{value}' is not a usable {what}. Use lower-case letters, digits and "
            f"underscores, starting with a letter."
        )
    return value


class ViewStore:
    """Reads and writes view definitions under one directory."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # -- paths -------------------------------------------------------------

    def _path(self, schema: str, name: str) -> Path:
        schema = _validate_ident(schema, "schema name")
        name = _validate_ident(name, "view name")
        # Both components are validated against IDENT_OK, so no separator or
        # dot can appear and the join cannot escape self.root.
        return self.root / schema / f"{name}.sql"

    # -- reading -----------------------------------------------------------

    @staticmethod
    def _parse(text: str) -> tuple[dict[str, str], str]:
        meta: dict[str, str] = {}
        lines = text.splitlines()
        i = 0
        for i, line in enumerate(lines):  # noqa: B007
            if not line.strip():
                continue
            match = _META_LINE.match(line)
            if not match:
                break
            meta[match.group(1).lower()] = match.group(2).strip()
        else:
            i = len(lines)
        return meta, "\n".join(lines[i:]).strip()

    def get(self, schema: str, name: str) -> StoredView | None:
        path = self._path(schema, name)
        if not path.is_file():
            return None
        meta, sql = self._parse(path.read_text(encoding="utf-8"))
        return StoredView(
            schema=path.parent.name,
            name=path.stem,
            sql=sql,
            owner=meta.get("owner", ""),
            description=meta.get("description", ""),
            updated_at=path.stat().st_mtime,
        )

    def list(self) -> list[StoredView]:
        out: list[StoredView] = []
        for path in sorted(self.root.glob("*/*.sql")):
            if not IDENT_OK.match(path.parent.name) or not IDENT_OK.match(path.stem):
                continue
            view = self.get(path.parent.name, path.stem)
            if view is not None:
                out.append(view)
        return out

    # -- writing -----------------------------------------------------------

    def save(self, view: StoredView) -> StoredView:
        """Validate and persist. The SQL must be a single read-only statement."""
        schema = _validate_ident(view.schema, "schema name")
        name = _validate_ident(view.name, "view name")

        if len(view.sql.encode()) > _MAX_SQL_BYTES:
            raise ViewStoreError("That view definition is too large (limit 256 KB).")

        # The same guard the console uses. A view can only ever hold a SELECT.
        sql = check_query(view.sql)

        stored = StoredView(
            schema=schema,
            name=name,
            sql=sql,
            owner=view.owner,
            description=view.description.strip()[:500],
        )
        path = self._path(schema, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".sql.tmp")
        tmp.write_text(stored.to_sql_file(), encoding="utf-8")
        tmp.replace(path)  # atomic, so a reader never sees a half-written view
        stored.updated_at = path.stat().st_mtime
        return stored

    def delete(self, schema: str, name: str) -> bool:
        path = self._path(schema, name)
        if not path.is_file():
            return False
        path.unlink()
        parent = path.parent
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
        return True

    # -- registration ------------------------------------------------------

    def register_into(
        self, con: duckdb.DuckDBPyConnection
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Create every stored view in *con*. Returns (tables, problems).

        Called during a catalog rebuild, while the connection is still writable.
        Views are retried once because one view may legitimately select from
        another, and ``list()`` returns them in alphabetical order rather than
        dependency order.

        Nothing here raises: a view whose underlying table has gone away is
        reported and skipped, so one broken definition cannot take down the
        catalog for everybody else.
        """
        pending = self.list()
        tables: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []

        for attempt in (1, 2):
            failed: list[StoredView] = []
            errors = []
            tables = []
            for view in pending:
                try:
                    # Re-check on the way in: the file could have been edited on
                    # disk since it was saved through the API.
                    sql = check_query(view.sql)
                    con.execute(f"CREATE SCHEMA IF NOT EXISTS {quote(view.schema)}")
                    con.execute(
                        f"CREATE OR REPLACE VIEW {quote(view.schema)}.{quote(view.name)} AS {sql}"
                    )
                    tables.append(self._describe(con, view))
                except Exception as exc:
                    failed.append(view)
                    errors.append(
                        {
                            "where": f"view {view.fqn}",
                            "message": str(exc).strip().split("\n")[0],
                        }
                    )
            if not failed or attempt == 2:
                break
            pending = failed

        return tables, errors

    def _describe(self, con: duckdb.DuckDBPyConnection, view: StoredView) -> dict[str, Any]:
        """The same shape ``Catalog`` produces for a file-backed table."""
        qualified = f"{quote(view.schema)}.{quote(view.name)}"
        cols = con.execute(f"DESCRIBE SELECT * FROM {qualified}").fetchall()
        rows = con.execute(f"SELECT count(*) FROM {qualified}").fetchone()[0]
        path = self._path(view.schema, view.name)
        return {
            "root": "views",
            "schema": view.schema,
            "table": view.name,
            "fqn": view.fqn,
            "kind": "view",
            "path": str(path),
            "relpath": f"{view.schema}/{view.name}.sql",
            "bytes": path.stat().st_size if path.is_file() else 0,
            "rows": int(rows),
            "columns": [{"name": c[0], "type": c[1], "family": type_family(c[1])} for c in cols],
            "owner": view.owner,
            "description": view.description,
        }
