# data-platform

**Start here:** [`docs/SETUP.md`](docs/SETUP.md) — clone to a working console in one
command, on a machine with nothing installed. Agents should read
[`AGENTS.md`](AGENTS.md) first; the HTTP contract is [`docs/API.md`](docs/API.md).

A read-only analytics console over a locked-down file share, with a Dagster +
dbt backend that turns email, spreadsheets and documents on that share into
queryable tables.

Three panes in one page: a **data grid**, a **SQL console**, and an **AI
console** that can see your session. Behind them, a pipeline that watches
folders for changes and never, under any circumstances, writes back to the
source.

```bash
uv sync          # or: just install
just seed        # generate a synthetic sample share  (dev laptop only - see below)
just doctor      # check configuration
just hooks       # install git hooks (once per clone - see below)
just test
```

> `just seed` writes invented data into `DP_SOURCE_ROOT`. It refuses to run once
> `DP_REQUIRE_RO_MOUNT=true`, which is what the work machine sets — but on a machine pointed at
> a real share with that unset, seed somewhere else: `dp seed --into ./sample`.

**Picking this up cold?** [`AGENTS.md`](AGENTS.md) is the canonical context for humans and AI
agents alike. [`docs/VISION.md`](docs/VISION.md) says what this is for and why;
[`docs/ROADMAP.md`](docs/ROADMAP.md) says where it stands and what happens next;
[`docs/adr/`](docs/adr/) says why each choice was made and what was rejected.

## The one rule

The source share is **read-only**. On the work machine it is a mapped `V:`
drive holding data that other people depend on, and a stray write would be a
real incident. That rule is enforced five independent ways, any one of which
would hold on its own:

| Layer | Mechanism |
| --- | --- |
| Mount *(operational)* | `mount -t drvfs V: /mnt/v -o ro` |
| Sandbox *(operational, needs `infra/`)* | systemd `ReadOnlyPaths=` / `docker -v …:ro` |
| Application | `dp_core.source.SourceFS` — has no write method, and a test asserts it never grows one |
| Engine | DuckDB opened `read_only=True`; a statement guard rejects `COPY`, `ATTACH`, `EXPORT` and every write verb |
| Proof | `tests/test_source_immutable.py` hashes the whole tree before and after a pipeline run and fails on any difference |

The first two are steps a human performs on the machine, not code in this repo — set
`DP_REQUIRE_RO_MOUNT=true` and the application refuses to start unless layer 1 actually
took. Layers 3-5 are in the code and covered by tests.

Everything the platform produces goes to `DP_WORK_ROOT`, which startup
validation refuses to let you place inside the source.

## Layout

```
packages/core        settings, the read-only source guard, work paths, sample-data seed
packages/hub         FastAPI: catalog, query, export, AI console; serves the frontend
packages/pipelines   Dagster assets and folder-change sensors
packages/transform   dbt project (dbt-duckdb)
packages/client      the pip-installable Python client (published separately)
frontend             Vite + React — not built yet; the hub serves a legacy console
infra                compose, systemd units, Caddy
docs                 architecture, runbook, incident playbook
```

## Data flow

```
V:\  (read-only)  ->  Dagster sensor  ->  extract  ->  bronze/*.parquet
                                                        |  dbt
                                                    warehouse.duckdb
                                                        |  external materialisation
                                                    gold/*.parquet  ->  hub  ->  UI
```

The full picture - including the source share as a queryable root in its own right, the saved-view
promotion loop, and what changes on a work machine - is the diagram in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#data-flow).

dbt's marts are written as external Parquet rather than left inside DuckDB, so
the hub can read them while dbt is building. DuckDB allows one writer *or* many
readers on a file, never both.

## Two machines, one repo

Development splits across a personal laptop and a work laptop, so nothing is
hardcoded — every path, host and credential comes from the environment.

| | Personal laptop | Work laptop / VPS |
| --- | --- | --- |
| `DP_SOURCE_ROOT` | `./data/sample_source` (synthetic) | `/mnt/v/...` (real, read-only) |
| Install | `just install` | `just install-all` |
| Purpose | frontend, hub, UI work | pipelines, real extraction |

The sample share is **generated, never copied** — `dp seed` builds fake trades,
instruments, `.eml` exports and a PDF with the same awkward shapes as the real
thing, including one deliberately corrupt file so the incident pipeline has
something to fail on. No work data, schema or hostname is ever committed.

## Reading the data from Python

Colleagues do not have to use the web console. There is a pip-installable
client:

```python
from dp_client import Hub

hub = Hub()  # url + token from config
df = hub.sql("SELECT * FROM gold.mart_daily_nav")  # -> pandas.DataFrame
```

It authenticates with an API token that resolves to its owner, so it grants the
same access as the console and nothing more. Tokens are read-only unless write
is granted at creation, and a token can never mint another token. Types survive
the round trip - a `DECIMAL(18,4)` arrives as a `Decimal` - because the
transport is Parquet rather than JSON. See `docs/CLIENT.md`.

## Configuration

Copy `.env.example` to `.env`. `just doctor` will tell you what is wrong.
