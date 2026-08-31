# Setting up a clone

Clone to working console, on a machine that has nothing. Written for the
locked-down case: no `just`, no Node, no admin rights.

If you are an agent picking this up, read [`../AGENTS.md`](../AGENTS.md) first —
two rules there override everything below.

---

## The short version

```bash
git clone https://github.com/LeonSavi/data-platform.git
cd data-platform
python scripts/bootstrap.py        # installs, seeds sample data, verifies
uv run dp-hub                      # http://127.0.0.1:8080
```

That is the whole thing. `bootstrap.py` is standard library only and needs
nothing but `uv` — deliberately, because it is the one command that has to work
before anything else does.

Add `--pipelines` to also install Dagster and dbt and build the data:

```bash
python scripts/bootstrap.py --pipelines     # ~300 MB more
```

`python scripts/bootstrap.py --check` verifies an existing clone and changes
nothing.

## What you actually need

| | |
| --- | --- |
| **Python 3.12** | 3.13 is not supported yet (`requires-python = ">=3.12,<3.13"`) |
| **uv** | `curl -LsSf https://astral.sh/uv/install.sh \| sh`, or `pipx install uv` |
| `just` | **optional.** Convenient, not required — every recipe has a plain equivalent below |
| Node | **not needed.** The TypeScript definitions are committed, not built |

## Two installs, on purpose

```bash
uv sync                      # core + hub. Enough to run the console.
uv sync --group pipelines    # + dagster and dbt (~300 MB), to build data.
```

The heavy half is excluded by default so a laptop that only runs the console
stays light. Both are real: `uv run pytest` works on either — on the light
install the two Dagster test modules are skipped rather than erroring.

## Optional pieces

Neither is installed or enabled by default. Both are wired by hand when you
want them.

**The SQL assistant.** Off unless `DP_LLM_BASE` *and* `DP_LLM_MODEL` are set.
The console notices and says so; nothing breaks.

> On a work machine, point it at a **local** model. It sends your *schema* —
> table and column names — to whatever that URL is. That is precisely the asset
> rule 2 of `AGENTS.md` protects, and this leak path does not go through git,
> so `.gitignore` and `gitleaks` are irrelevant to it.

**The Python client.** `data-platform-client` is a separate workspace package in
the `dev` group only — a default `uv sync` does not install it and nothing
reaches an internal package registry. See [`CLIENT.md`](CLIENT.md).

## Everything, with and without `just`

| What | `just` | plain |
| --- | --- | --- |
| set up a clone | — | `python scripts/bootstrap.py` |
| light install | `just install` | `uv sync` |
| full install | `just install-all` | `uv sync --group pipelines` |
| sample data | `just seed` | `uv run dp seed` |
| the console | `just hub` | `uv run dp-hub` |
| console + workspaces | `just demo` | `DP_TRUST_USER_HEADER=true DP_SHARED_VIEW_SCHEMAS=scratch,risk uv run dp-hub` |
| tests | `just test` | `uv run pytest` |
| lint | `just lint` | `uv run ruff check . && uv run ruff format --check .` |
| doc checks | `just check-docs` | `uv run python scripts/check-links.py && uv run python scripts/check-status.py` |
| API contract | `just contract` | `uv run python scripts/gen-contract.py` |
| config report | `just doctor` | `uv run dp doctor` |
| Dagster UI | `just dagster` | `DAGSTER_HOME="$(realpath data/work)/dagster" uv run dagster dev -m dp_pipelines.definitions` |
| whole pipeline | `just pipeline` | `DAGSTER_HOME="$(realpath data/work)/dagster" uv run dagster asset materialize --select '*' -m dp_pipelines.definitions` |

`DAGSTER_HOME` must be **absolute** — Dagster refuses a relative path.

## Configuration

`bootstrap.py` copies `.env.example` to `.env` if you have none. Everything is
`DP_`-prefixed and defined once in `dp_core.settings.Settings`; `.env.example`
documents each one.

The three that matter on day one:

```ini
DP_SOURCE_ROOT=./data/sample_source   # the synthetic tree. On the work box: /mnt/v/...
DP_WORK_ROOT=./data/work              # everything this platform writes
DP_REQUIRE_RO_MOUNT=false             # set true on the work machine
```

`.env` is gitignored. Real paths, the real agenda header (`DP_AGENDA_COLUMNS`)
and any endpoint go there, never into a tracked file.

## Behind a corporate proxy

`uv` honours the standard variables and needs your organisation's root CA:

```bash
export UV_NATIVE_TLS=1                 # use the system trust store
export SSL_CERT_FILE=/path/to/corp-root.pem
export HTTPS_PROXY=http://proxy:8080
```

An internal mirror instead of PyPI:

```bash
export UV_INDEX_URL=https://artifactory.example/api/pypi/pypi/simple
```

The same root CA matters to the Python client, which takes `verify=`:

```python
Hub("https://data.internal", verify="/path/to/corp-root.pem")
```

## Did it work?

```bash
python scripts/bootstrap.py --check
```

Then open the console and run the query it pre-fills. You should see a table
browser on the left, results in the middle, and a **Download** menu offering
seven formats.

If the catalog is empty, no data has been built yet — that is the
`--pipelines` step.

## Then what

- [`../AGENTS.md`](../AGENTS.md) — the two rules, the conventions, and the
  gotchas that have already cost someone a day
- [`VISION.md`](VISION.md) — what this is for
- [`ROADMAP.md`](ROADMAP.md) — what exists and what is next
- [`API.md`](API.md) — the HTTP contract
- [`WORK-LAPTOP.md`](WORK-LAPTOP.md) — pointing it at the real share
