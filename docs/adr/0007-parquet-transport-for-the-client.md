# ADR-0007: The client transports Parquet, not JSON

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The hub exposes two ways to get rows out: `POST /api/query`, which returns JSON, and
`POST /api/export`, which streams a file in one of seven formats.

The obvious choice for a client is the JSON endpoint — it is the one that looks like an API.

## Decision

`Hub.sql()` goes through **`/api/export` with `format: "parquet"`**.

`Hub.preview()` keeps the JSON path for quick looks, and its docstring says plainly that it is
lossy.

## Consequences

| | `/api/query` (JSON) | `/api/export` (Parquet) |
| --- | --- | --- |
| Row ceiling | `max_row_limit`, 50,000 | `export_limit`, 1,000,000 |
| Types | Decimal → float, timestamp → string | exact |
| Timeout | `query_timeout` | `query_timeout * 4` |

For a client whose users do arithmetic on prices, a `DECIMAL(18,4)` silently becoming a float is
not a detail — it is a wrong answer that looks right. A test pins that `Decimal` and `Timestamp`
survive the round trip, so nobody "optimises" this back to JSON.

- Every `sql()` call writes a temp file server-side. That already happens for every download and
  is cleaned up on a background task.
- Slightly heavier than JSON for a three-row result — hence `preview()`.
- pandas and pyarrow are base dependencies of the client rather than extras. A data client that
  cannot return a DataFrame out of the box does not do its job.

## Alternatives rejected

**JSON.** Type-lossy and capped twenty times lower.

**Arrow IPC over the wire.** Marginally faster than Parquet and would need a new endpoint. The
Parquet export already existed, was already tested, and already streamed.

**A `/api/query` that returns Arrow.** Sensible eventually. It would mean two representations of
the same endpoint and a version negotiation, for a gain the export path already delivers.
