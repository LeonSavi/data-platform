# ADR-0005: dbt marts land as external Parquet

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

dbt builds models into `warehouse.duckdb`. The hub serves queries from a read-only DuckDB
connection. Both want the same file.

**DuckDB permits one writer or many readers, never both.** If dbt holds the warehouse open for
writing while the hub has a read handle on it, the hub's connection fails — intermittently, under
load, at whatever moment the pipeline happens to run.

## Decision

Staging and intermediate models stay inside `warehouse.duckdb`. **Marts are materialised as
external Parquet** into `DP_GOLD_DIR`, configured via `external_root` in the dbt-duckdb profile.

The hub's catalog scans that folder as an ordinary root. It needs no knowledge of dbt at all —
which is convenient, because scanning a folder of Parquet is precisely what the catalog was
already built to do.

## Consequences

- The lock contention disappears rather than being managed. There is no window in which the hub
  and dbt want the same file.
- A mart becomes queryable the moment dbt writes it, with no handoff step.
- Gold is duplicated as Parquet alongside the warehouse's copy of staging/intermediate. Small
  and worth it.
- The client and any external consumer can read gold directly as files, without DuckDB.
- Promoting a saved view to dbt has to emit `ref()` for a gold mart rather than `source()` —
  gold marts *are* dbt models, and sourcing one forks the lineage and lets dbt schedule the two
  in the wrong order.

## Alternatives rejected

**Everything inside `warehouse.duckdb`.** The lock problem, unmanaged.

**Build to `warehouse.build.duckdb`, then `os.replace()` it.** Atomic, and keeps everything in
one engine. Retained as a documented escape hatch if the hub ever needs to read `.duckdb`
directly, but it adds a swap step and a moment of ambiguity for no benefit today.

**Postgres for marts.** A second engine to operate, for the same reasons rejected in
[ADR-0001](0001-duckdb-over-postgres.md).
