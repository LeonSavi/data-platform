# ADR-0002: The source share is read-only, enforced five ways

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

`DP_SOURCE_ROOT` points at a mapped `V:` drive holding live company data that other teams depend
on. A stray write would be a real incident, and the kind that is discovered late.

"We will be careful" is not an enforcement mechanism. Neither is a code review convention, once
more than one person — or one agent — is touching the code.

## Decision

Five **independent** layers, each of which holds if every other one fails.

| # | Layer | Mechanism |
| --- | --- | --- |
| 1 | Mount *(operational)* | `mount -t drvfs V: /mnt/v -o ro` |
| 2 | Sandbox *(operational)* | systemd `ReadOnlyPaths=` / `docker -v …:ro` |
| 3 | Application | `dp_core.source.SourceFS` — has no write method |
| 4 | Engine | DuckDB `read_only=True`; `check_query()` rejects every write verb |
| 5 | Proof | Hash the whole tree before and after; fail on any difference |

Layer 3 is enforced by two tripwires in `tests/test_source.py`: one asserts `SourceFS`'s public
surface is *exactly* the read-only method list, so adding a method fails CI; the other walks the
module's AST for write calls, so docstrings mentioning "write" are fine but
`open(..., "w")` is not.

Layer 5 is `assert_source_unchanged` in `tests/conftest.py`, and there are tests of the
*detector* — proving it catches a modification, a creation and a deletion — because a proof that
cannot fail proves nothing.

Layers 1 and 2 are **actions on the machine, not code in this repo** — and `infra/` is not
built yet, so layer 2 does not exist anywhere today. That is why `DP_REQUIRE_RO_MOUNT=true`
matters: it makes the application verify layer 1 from the inside and refuse to start if it
did not take. Layers 3, 4 and 5 are code, and are tested.

`Settings.check()` additionally refuses a `DP_WORK_ROOT` located inside `DP_SOURCE_ROOT`,
and `dp seed` refuses to write synthetic data anywhere inside the source root when
`DP_REQUIRE_RO_MOUNT` is set — `--force` does not override that.

## Consequences

- The promise is testable rather than cultural. Every test that runs real extraction wraps it in
  the hash check.
- Adding a write method to `SourceFS` requires deleting a test that says, in words, why you
  should not.
- `DP_REQUIRE_RO_MOUNT=true` makes the hub refuse to start if the OS would let it write —
  intended for the work machine, off on a dev laptop where the synthetic tree is writable by
  design.
- Some duplication of intent across layers. That is the point.

## Alternatives rejected

**Mount read-only and trust it.** One layer, and the one most likely to be silently wrong after
a reboot, a WSL upgrade or a colleague remounting to copy something.

**A code review rule.** Does not survive the first agent-written commit.

**Copy the data first, work on the copy.** Solves the write risk by creating a stale second copy
and an ingestion step — see [ADR-0001](0001-duckdb-over-postgres.md).
