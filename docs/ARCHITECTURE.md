# Architecture

## What this is

A read-only analytics console over a locked-down file share, plus the pipeline
that fills it. One page gives you a data grid, a SQL console and an AI console;
behind it Dagster watches folders on the share, extracts what changed, and dbt
turns it into queryable tables.

It descends from `ParquetHub.py`, a single-file DuckDB console that already
solved the hard parts — catalog scanning, a statement guard, streaming exports
in seven formats. Those parts are carried over rather than rewritten.

## Decisions

The reasoning behind each, with the alternatives rejected, is in
[`adr/`](adr/). This table is the summary.


| Decision | Why | Cost accepted |
| --- | --- | --- |
| **DuckDB**, not Postgres | The source is files. DuckDB reads Parquet/CSV in place with no ingestion step, and `read_only=True` is a real engine-level lock. | Single-writer. Handled by materialising marts as external Parquet. |
| **Monorepo**, one public repo | Frontend and backend share one contract; a generated `schema.d.ts` from FastAPI's OpenAPI keeps them honest across two laptops. | Backend is public too. Enforced by generating sample data rather than copying it. |
| **uv workspace** | One lockfile, per-package dependencies, and `--group pipelines` keeps the ~300 MB of dagster/dbt off the laptop that only does frontend work. | — |
| **Vite + React**, built offline | The console needs a virtualised grid, a real SQL editor and a streaming chat pane. Bundling at build time keeps the runtime free of CDN calls, so the work box stays air-gapped. | Node is needed to build, though never to run. |
| **Command console, not a shell** | A pty in the browser is remote code execution and would bypass every read-only guard. A fixed verb set cannot. | No arbitrary commands. Deliberate. |
| **Polling sensor**, not inotify | Filesystem events do not propagate across drvfs/9p for Windows drives under WSL. A watcher appears to work, then silently misses files. | Up to `DP_SENSOR_INTERVAL` seconds of latency. |

## The read-only guarantee

Five independent layers. Each holds if the others fail.

1. **Mount** — `mount -t drvfs V: /mnt/v -o ro`. See `RUNBOOK.md`.
2. **Sandbox** — systemd `ReadOnlyPaths=` / `ProtectSystem=strict`, or
   `docker -v /mnt/v:/data/source:ro`.
3. **Application** — `dp_core.source.SourceFS` is the only sanctioned handle.
   Every path is resolved (following symlinks) and must land inside the root.
   It exposes no write method; `test_public_api_is_exactly_the_read_only_surface`
   fails if one appears, and `test_module_contains_no_write_calls` walks the
   module's AST for write calls.
4. **Engine** — the catalog connection is `duckdb.connect(..., read_only=True)`,
   and `check_query()` blanks string literals and comments before rejecting
   multi-statement input and every write verb.
5. **Proof** — `assert_source_unchanged` hashes the entire tree before and after
   a block and fails on any addition, deletion or modification. Tests of the
   detector itself prove it catches all three.

`Settings.check()` also refuses a `DP_WORK_ROOT` located inside `DP_SOURCE_ROOT`.

## Data flow

Solid arrows carry data. Dotted arrows are optional or advisory. The thick arrow is the only way
into the source, and it only reads.

```mermaid
flowchart TB
  subgraph SOURCE["1 · Source — read-only, never written to"]
    SHARE[("DP_SOURCE_ROOT<br/>parquet · csv · xlsx · eml · pdf")]
  end

  subgraph BUILD["2 · Build — packages/pipelines + packages/transform"]
    SENSOR{{"polling sensor · off until enabled<br/>waits for size and mtime to hold<br/>across two consecutive polls"}}
    EXTRACT["Dagster · 8 extract assets<br/>trades · positions · instruments · counterparties<br/>emails · documents · agenda · agenda_products"]
    BRONZE[("bronze/*.parquet<br/>immutable landings")]
    DBT["dbt<br/>7 staging views → 3 intermediate tables → 5 marts"]
    GOLD[("gold/*.parquet<br/>marts, materialized external")]
  end

  subgraph SERVE["3 · Serve — packages/hub"]
    CATALOG["Catalog · read-only DuckDB<br/>schemas: source + bronze + gold"]
    VIEWS[("saved views<br/>stored SQL, no data copied")]
    GUARD{{"check_query<br/>one read-only statement, or refused"}}
    REST["HTTP API · 16 operations<br/>openapi.json → api.d.ts"]
  end

  CONSOLE["Console<br/>legacy.html → api.js"]
  CLIENT["Python client<br/>optional"]
  ASSIST["SQL assistant<br/>optional"]

  SHARE ==>|"SourceFS — the only way in"| EXTRACT
  SENSOR -.->|"triggers a run"| EXTRACT
  EXTRACT --> BRONZE --> DBT --> GOLD
  SHARE -->|"queryable before the pipeline has ever run"| CATALOG
  BRONZE --> CATALOG
  GOLD --> CATALOG
  VIEWS --> CATALOG
  CATALOG --> GUARD --> REST
  REST --> CONSOLE
  REST -.-> CLIENT
  CONSOLE -.->|"schema only, never rows"| ASSIST
  VIEWS -.->|"promote to a dbt model"| DBT

  classDef optional stroke-dasharray: 5 5
  class CLIENT,ASSIST optional
```

Two edges here are easy to miss, and the old drawing hid both:

- **The share is a hub root of its own.** `source` is a schema alongside `bronze` and `gold`, so
  the console can query the raw files where they sit, before the pipeline has ever run. That is
  the demo that convinces people: nothing was ingested, nothing was copied.
- **A saved view can become a dbt model.** `POST /api/views/.../promote` renders one as SQL with
  `ref()` and `source()` calls plus a schema entry. It writes nothing; a human commits it. That is
  the loop from "an analyst answered their own question" back into the pipeline.

### What changes when you point it at the company share

Four labels, and nothing else. Every box, every arrow, and every bronze and gold column name is
identical on both machines. That is the whole design, and the reason this diagram does not need a
second version.

| In the diagram | Personal laptop | Company laptop |
| --- | --- | --- |
| `DP_SOURCE_ROOT` | `./data/sample_source` - synthetic, generated by `dp seed` | `/mnt/v/...` - the mapped `V:` drive, mounted read-only |
| the work root behind `bronze/` and `gold/` | `./data/work`, inside the repo | local disk outside the share; startup refuses if it is inside |
| the read-only guarantee | `DP_REQUIRE_RO_MOUNT=false` - the sample tree is writable on purpose | **`DP_REQUIRE_RO_MOUNT=true`** - the hub refuses to start if the OS would let it write |
| what the agenda extract validates | the synthetic header | the real header, via `DP_AGENDA_COLUMNS` in `.env` only |

The last row matters more than it looks. `DP_AGENDA_COLUMNS` changes *what is validated*, never
what is published: the bronze and gold column names are fixed and generic, so pointing this at a
real workbook cannot leak its schema into the repo. See rule 2 in [`../AGENTS.md`](../AGENTS.md).

### Editing this diagram

It is [Mermaid](https://mermaid.js.org) in a fenced block - plain text, no build step, no image to
regenerate, and GitHub renders it natively. To change it, edit the block; to check it still parses
before committing, paste it into mermaid.live or run
`npx @mermaid-js/mermaid-cli -i d.mmd -o d.svg`. A diagram that fails to parse renders as a raw
code block rather than erroring, so the check is worth it.

Two rules if you edit it. Keep it at the level of **layers, not individual models** - adding a dbt
model or an extract asset should not require touching it. And avoid the two-character sequence
`](` anywhere inside, because `scripts/check-links.py` has no fence awareness and will try to
resolve it as a link.

**Why marts leave DuckDB.** DuckDB permits one writer or many readers on a
file, never both. If dbt holds `warehouse.duckdb` open, the hub's read-only
handle fails intermittently and under load. External Parquet removes the
contention entirely, and it is exactly the shape `Catalog` was built to scan.

## The AI layer

Two distinct roles, deliberately not the same component.

**The in-app assistant** writes SQL. It talks to any OpenAI-compatible
`/chat/completions` endpoint via `DP_LLM_BASE` — Ollama, vLLM, llama.cpp,
LiteLLM, or a hosted API. Only the schema is sent: table names, column names,
types, row counts. Never row values. What it produces lands in a draft box; a
human presses *Put in editor*, and it still has to clear `check_query`.

**The agent** fixes backend errors. That is Hermes, which is installed on this
machine at `~/.hermes/hermes-agent` and supports `copilot` as a model provider
(`GITHUB_TOKEN`), which is how a work Copilot licence gets used. Hermes exposes
four surfaces we could attach to:

| Surface | Command | Shape |
| --- | --- | --- |
| Backend gateway | `hermes serve` | JSON-RPC / WebSocket on `127.0.0.1:9119` |
| Editor protocol | `hermes acp` | ACP over stdio |
| MCP server | `hermes mcp serve` | Model Context Protocol |
| OpenAI proxy | `hermes proxy start` | OpenAI-compatible — but upstreams are Nous Portal and xAI only, **not** Copilot |

Because the proxy does not front Copilot, the Copilot licence is reached by
running Hermes *as the agent* with `--provider copilot`, not by pointing
`DP_LLM_BASE` at it.

The most useful direction is the reverse of what you might expect: rather than
this platform calling Hermes, **Hermes connects to this platform** as an MCP
server (`hermes mcp add`), so the agent gets typed tools — `query_sql`,
`get_catalog`, `get_incident`, `list_runs` — instead of a pasted blob. The
`\fix` verb in the console then becomes a thin trigger over `hermes serve`.

## Incidents

A Dagster failure sensor writes `data/work/incidents/<run_id>/` containing
`incident.json` and a paste-ready `incident.md`: run and asset identity, the
full traceback, git SHA and lockfile hash, the offending input's path and
**schema only** — never row values — dbt's compiled SQL when the failure was in
dbt, the log tail, and a one-line repro command.

No agent runs autonomously in production. The bundle is consumed three ways:
rendered in the UI, piped to a coding agent with `dp incident <id> --format=md`,
or handed to Hermes by `\fix <id>`.

`incidents/PLAYBOOK.md` is the human half — failure modes you have seen, and
what fixed them. The bundle links into it, so the agent gets accumulated
knowledge and not just a stack trace.
