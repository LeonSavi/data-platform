# Architecture decision records

One file per decision, recording what was chosen, what was rejected, and what was accepted as a
cost. They exist so a decision is not silently re-litigated — or worse, helpfully undone by
someone (or something) who could not see why it was made.

**An accepted ADR is never edited.** If a decision changes, write a new one that supersedes it
and mark the old one `Superseded by NNNN`. Editing history in place is how you end up unable to
trust any of it.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-duckdb-over-postgres.md) | DuckDB, not Postgres | Accepted |
| [0002](0002-read-only-source-five-layers.md) | The source share is read-only, enforced five ways | Accepted |
| [0003](0003-views-not-tables.md) | The division saves views, not tables | Accepted |
| [0004](0004-polling-not-inotify.md) | Poll the share; do not watch it | Accepted |
| [0005](0005-external-parquet-marts.md) | dbt marts land as external Parquet | Accepted |
| [0006](0006-api-tokens-read-only-default.md) | API tokens, read-only by default | Accepted |
| [0007](0007-parquet-transport-for-the-client.md) | The client transports Parquet, not JSON | Accepted |
| [0008](0008-public-repo-internal-package.md) | Public source, internal package | Accepted |
| [0009](0009-monorepo.md) | One monorepo, not split repos | Accepted |
| [0010](0010-command-console-not-shell.md) | A command console, not a shell | Accepted |
| [0011](0011-generation-numbered-catalog-files.md) | Generation-numbered catalog files | Accepted |
| [0012](0012-obligations-as-data.md) | The operational calendar is data, not orchestration | Accepted |

## Format

    # ADR-NNNN: Title
    - Status / Date
    ## Context      what forced a decision
    ## Decision     what was chosen
    ## Consequences what this costs, honestly
    ## Alternatives rejected, and why
