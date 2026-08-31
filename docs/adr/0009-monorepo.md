# ADR-0009: One monorepo, not split repos

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The project has parts with genuinely different audiences and lifecycles: a FastAPI server, a
Dagster/dbt pipeline, a browser frontend, and a pip-installable client that colleagues install
independently. Development also splits across two machines that never share data.

## Decision

**One repository**, a `uv` workspace with several packages, some of which are published
separately.

```
packages/core        settings, the read-only source guard
packages/hub         FastAPI: catalog, query, export
packages/pipelines   Dagster assets and sensors
packages/transform   dbt project
packages/client      published to the internal registry
frontend/            built offline, served by the hub
```

## Consequences

- **The API contract cannot silently drift.** A breaking change to an endpoint and the client
  update that follows it land in the same commit, and the client's contract tests fail
  immediately if they do not.
- Dependency groups keep the tree light where it needs to be: `uv sync` installs core + hub;
  `--group pipelines` adds the ~300 MB of dagster and dbt that only the work machine runs.
- The client is a *workspace member* but not a runtime dependency of anything on the server, and
  its wheel is verified to contain no `dp_core` or `dp_hub`.
- One `uv.lock` for everything, so a dependency conflict surfaces at lock time rather than in
  production.
- A `uv sync` without `--group pipelines` uninstalls dagster, which breaks the pipeline tests
  until you re-sync. Mildly annoying; worth the lighter default.

## Alternatives rejected

**Separate repos per component.** Independent versioning and access control, and the client could
be private while the server is public. Costs a contract-sync step on every API change and two
release pipelines, to solve a coordination problem that one repo does not have.

**Monorepo now, split later.** What this effectively is. Extraction stays possible: the client
already has no server imports.
