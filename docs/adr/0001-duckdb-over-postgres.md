# ADR-0001: DuckDB, not Postgres

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The source is a folder of files — Parquet, CSV, and whatever the pipeline extracts from email
and PDFs. Something has to answer SQL over it.

The reflex answer is a database server: stand up Postgres, load the data, query it. That runs
straight into the constraint this project exists under. Loading means copying, copying means a
second copy that goes stale, and a second copy is a second place company data has to be governed
and eventually deleted. It also means an ingestion step between a file appearing and anyone
being able to ask about it, plus a server to run, back up and patch — for a division with no DBA.

## Decision

Use **DuckDB**, reading the files in place.

Each root is scanned into a database of *views* over file paths; no data is copied into it. The
query connection is opened `read_only=True`, so DDL and DML fail in the engine rather than being
caught by application code.

## Consequences

- A file dropped on the share is queryable after a rescan, with no ingestion.
- `read_only=True` is a real lock, which is layer 4 of [ADR-0002](0002-read-only-source-five-layers.md).
- Hive-partitioned folders, multi-part datasets and loose CSVs are all handled natively.
- **DuckDB allows one writer or many readers, never both.** That constraint propagates: it is
  why marts are external Parquet ([ADR-0005](0005-external-parquet-marts.md)) and why the catalog
  is generation-numbered ([ADR-0011](0011-generation-numbered-catalog-files.md)).
- Concurrency is per-process, not a server. Fine for a division-sized console; it would not
  survive being a shared OLTP backend, which it is not.
- `pytz` turns out to be a hidden lazy dependency for tz-aware datetimes. Declared explicitly.

## Alternatives rejected

**Postgres.** A real server with real concurrency, and other VPS services could query it. But it
needs an ingestion pipeline before anything is queryable, a second copy of the data, and someone
to operate it. The read-only guarantee would become an application-level convention rather than
an engine-level fact.

**ClickHouse.** Faster still at scale, and the same objections apply with more operational
weight. The data here is measured in millions of rows, not billions.

**Pandas/Polars directly.** No SQL surface, which is the one thing the analysts already know.
