# ADR-0011: Generation-numbered catalog files

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

`Catalog.refresh()` rebuilds the database of views over the data folders. The original
implementation held the catalog lock while closing the read connection, then replaced the file in
place.

Two things were wrong with that, and both were found by probing a running server rather than by
reading the code.

**`DuckDBPyConnection.close()` blocks until every cursor opened from it has finished.** So a
rescan parked itself behind the longest-running query — measured blocks of 29, 54 and 61
seconds — and every subsequent query blocked on the same lock. It also delayed the timeout
timer's `interrupt()`, so a query with a 30-second cap returned after 55 seconds still claiming
it had been stopped at 30. In-flight exports died with a raw `No open result set`.

Saving a view triggers a refresh ([ADR-0003](0003-views-not-tables.md)), so this was not a rare
admin action — it fired whenever a colleague pressed Save.

**DuckDB caches database instances by path, per process.** The first fix — swap in a new
connection, drain the old one in the background — reused the same filename, so re-opening it
while the old connection was still draining handed back the *old* database. The catalog listed
new views that queries could not see.

## Decision

Each rebuild writes a **new file**, `catalog-<generation>.duckdb`.

The build happens with no lock held. A short lock swaps in a connection to the new file. The
retired connection is closed on a **background thread**, and its file deleted once the last
cursor has drained. Stale generations from a previous process are swept at startup.

## Consequences

- Rescan during a running query: **0.14s**, against 29–62s before. A trivial `SELECT` during a
  rescan: **0.01s**, against ~28s.
- Queries already running finish against the retired generation, which stays readable until they
  are done — no more `No open result set`.
- The query timeout works, because nothing holds the connection lock any more.
- Two locks now exist and their roles must not be confused: `_scan_lock` serialises whole
  rebuilds, `_state_lock` is held for microseconds to swap a connection.
- Briefly more than one catalog file on disk. They are deleted as they drain.

## Alternatives rejected

**Close the old connection before opening the new one.** The original bug.

**`os.replace()` onto a fixed filename.** Atomic at the filesystem level and defeated by DuckDB's
instance cache — the fix that did not work.

**One connection per query.** Removes the swap problem and re-opens the database for every
request, throwing away DuckDB's caching.
