"""Turn a saved view into a dbt model.

The view workspace is meant to be an on-ramp, not a dead end. An analyst
prototypes as a view; when it proves useful the backend team promotes it into
``packages/transform/models/`` where it gets tests, lineage and a schedule.

This module does the mechanical part of that promotion: rewriting bare table
references into dbt ``source()`` and ``ref()`` calls. It is deliberately honest
about what it could not resolve rather than guessing - anything it did not
recognise comes back in ``unresolved`` for a human to fix.

Rewriting only happens at *code* positions. ``mask_literals`` gives a
same-length copy of the SQL with strings and comments blanked, so a table name
that merely appears inside a string literal is left alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from dp_hub.sqlguard import mask_literals

__all__ = ["DbtModel", "to_dbt_model"]

# schema.table, optionally double-quoted on either side
_QUALIFIED = re.compile(
    r'(?<![\w."])'
    r'(?:"(?P<qs>[^"]+)"|(?P<s>[a-zA-Z_][\w$]*))'
    r"\s*\.\s*"
    r'(?:"(?P<qt>[^"]+)"|(?P<t>[a-zA-Z_][\w$]*))'
    r'(?![\w."])'
)


@dataclass
class DbtModel:
    name: str
    sql: str
    schema_yml: str
    path: str
    unresolved: list[str] = field(default_factory=list)
    sources_used: list[str] = field(default_factory=list)
    refs_used: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "sql": self.sql,
            "schema_yml": self.schema_yml,
            "unresolved": self.unresolved,
            "sources_used": self.sources_used,
            "refs_used": self.refs_used,
        }


def to_dbt_model(
    *,
    name: str,
    sql: str,
    description: str,
    owner: str,
    columns: list[dict[str, str]],
    catalog_fqns: set[str],
    view_names: dict[str, str],
    dbt_schemas: frozenset[str] = frozenset({"gold"}),
    layer: str = "marts",
    materialized: str = "external",
) -> DbtModel:
    """Rewrite *sql* into a dbt model.

    Three kinds of reference get three different treatments:

    * A table in a schema dbt already builds - ``gold`` - becomes ``ref()``.
      Those marts *are* dbt models, so referencing them as sources would fork
      the lineage and let dbt schedule the promoted model before its input.
    * Any other catalogued table becomes ``source()``.
    * Another saved view becomes ``ref()`` under the name it would be promoted
      as, so promoting a chain of views in order produces a working graph.
    """
    masked = mask_literals(sql)
    replacements: list[tuple[int, int, str]] = []
    sources_used: list[str] = []
    refs_used: list[str] = []
    unresolved: list[str] = []

    for match in _QUALIFIED.finditer(masked):
        schema = (match.group("qs") or match.group("s") or "").lower()
        table = (match.group("qt") or match.group("t") or "").lower()
        fqn = f"{schema}.{table}"

        if fqn in view_names:
            model = view_names[fqn]
            replacements.append((match.start(), match.end(), "{{ ref('" + model + "') }}"))
            refs_used.append(model)
        elif schema in dbt_schemas and fqn in catalog_fqns:
            # Already a dbt model - ref it so lineage and ordering stay correct.
            replacements.append((match.start(), match.end(), "{{ ref('" + table + "') }}"))
            refs_used.append(table)
        elif fqn in catalog_fqns:
            rewritten = "{{ source('" + schema + "', '" + table + "') }}"
            replacements.append((match.start(), match.end(), rewritten))
            sources_used.append(fqn)
        else:
            # Could be a CTE alias or a struct field access - flag, do not guess.
            unresolved.append(fqn)

    out = sql
    for start, end, text in sorted(replacements, reverse=True):
        out = out[:start] + text + out[end:]

    header = [
        "{{",
        f"  config(materialized='{materialized}')",
        "}}",
        "",
        f"-- Promoted from the view workspace ({name}).",
    ]
    if owner:
        header.append(f"-- Original author: {owner}")
    if unresolved:
        header.append(
            "-- NOTE: these references were not recognised and need checking by hand: "
            + ", ".join(sorted(set(unresolved)))
        )
    model_sql = "\n".join(header) + "\n\n" + out.strip() + "\n"

    yml_lines = [
        "version: 2",
        "",
        "models:",
        f"  - name: {name}",
        f"    description: {description or 'Promoted from the view workspace.'}",
        "    columns:",
    ]
    for col in columns:
        yml_lines.append(f"      - name: {col['name']}")
        yml_lines.append(f'        description: ""   # {col.get("type", "")}')
    if not columns:
        yml_lines.append("      # add column documentation and tests here")

    return DbtModel(
        name=name,
        sql=model_sql,
        schema_yml="\n".join(yml_lines) + "\n",
        path=f"packages/transform/models/{layer}/{name}.sql",
        unresolved=sorted(set(unresolved)),
        sources_used=sorted(set(sources_used)),
        refs_used=sorted(set(refs_used)),
    )
