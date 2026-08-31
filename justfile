# Task runner. `just` with no argument lists everything.
# Install: pacman -S just   |   brew install just   |   cargo install just

# Read .env, so these recipes and the application agree about where things are.
# DP_WORK_ROOT may be relative; recipes resolve it with realpath where an
# absolute path is required (Dagster refuses a relative DAGSTER_HOME).
set dotenv-load := true

WORK := '${DP_WORK_ROOT:-./data/work}'

default:
    @just --list

# --- setup -----------------------------------------------------------------

# Install the light stack (core + hub). Enough for frontend work.
install:
    uv sync

# Install everything including dagster + dbt (~300 MB). Work laptop / VPS.
install-all:
    uv sync --group pipelines

# Install the git hooks. Do this once per clone - gitleaks and the data-file
# guard do nothing until you do, and CI is the only other thing that runs them.
hooks:
    uv tool run pre-commit install
    @echo "hooks installed - run 'uv tool run pre-commit run --all-files' to check the tree now"

# Generate the synthetic sample source tree.
seed *ARGS:
    uv run dp seed {{ARGS}}

# Check configuration and the source share.
doctor:
    uv run dp doctor

# --- quality ---------------------------------------------------------------

test:
    uv run pytest

# Check the docs still describe reality: links resolve, status claims hold.
check-docs:
    uv run python scripts/check-links.py
    @uv run python scripts/check-status.py
    @uv run python scripts/gen-api-docs.py --check

lint:
    uv run ruff check .
    uv run ruff format --check .
    uv run python scripts/check-links.py
    uv run python scripts/gen-contract.py --check
    uv run python scripts/gen-api-docs.py --check

fmt:
    uv run ruff check --fix .
    uv run ruff format .

check: lint test

# --- run -------------------------------------------------------------------

# The hub API + UI.
hub:
    uv run dp-hub

# Dagster UI at http://127.0.0.1:3000. Needs `just install-all`.
# DAGSTER_HOME must be absolute - Dagster refuses a relative path.
dagster:
    @mkdir -p {{WORK}}/dagster
    DAGSTER_HOME="$(realpath {{WORK}})/dagster" uv run dagster dev -m dp_pipelines.definitions

# Run the whole pipeline once, headless: extract -> dbt build -> gold parquet.
pipeline:
    @mkdir -p {{WORK}}/dagster
    DAGSTER_HOME="$(realpath {{WORK}})/dagster" uv run dagster asset materialize --select '*' -m dp_pipelines.definitions

# Resolve DP_WORK_ROOT the same way the application does, so every recipe
# below agrees with what `just pipeline` actually wrote. Hardcoding $PWD here
# silently built against the wrong bronze whenever the work root was elsewhere.
# Run just the dbt half (models + tests) against whatever is already in bronze.
dbt *ARGS:
    DP_BRONZE_DIR={{WORK}}/bronze \
    DP_GOLD_DIR={{WORK}}/gold \
    DP_WAREHOUSE={{WORK}}/warehouse.duckdb \
    DBT_LOG_PATH={{WORK}}/dbt/logs \
    uv run dbt {{ARGS}} --project-dir packages/transform --profiles-dir packages/transform \
        --target-path {{WORK}}/dbt/target

# Just the agenda: re-read the workbook and rebuild everything downstream of
# it, without re-extracting the rest of the share.
#
# Both keys have to be named: one multi_asset produces them and it does not
# support subsetting. And `*` is Dagster's "all downstream" - unlike dbt, a
# trailing `+` means one layer only.
agenda:
    @mkdir -p {{WORK}}/dagster
    DAGSTER_HOME="$(realpath {{WORK}})/dagster" uv run dagster asset materialize \
        --select 'bronze_agenda*,bronze_agenda_products*' -m dp_pipelines.definitions

# Render the dbt DAG in a browser (dbt's own docs site).
dbt-docs:
    just dbt docs generate
    just dbt docs serve

# The hub with view workspaces switched on, for local demos.
# NOTE: DP_TRUST_USER_HEADER makes the hub believe X-Forwarded-User. That is
# only safe behind a proxy that strips the header from client requests. Fine
# here because it binds to loopback; never set it on an exposed port.
demo:
    DP_TRUST_USER_HEADER=true \
    DP_SHARED_VIEW_SCHEMAS=scratch,risk \
    uv run dp-hub

# Regenerate the API contract: openapi.json, api.d.ts and docs/API.md.
# All three are committed, so a clone gets typed without needing Node.
#   plain: uv run python scripts/gen-contract.py && uv run python scripts/gen-api-docs.py
contract:
    uv run python scripts/gen-contract.py
    uv run python scripts/gen-api-docs.py

# Set up a fresh clone. Plain python, because it has to work before `just` does.
#   plain: python scripts/bootstrap.py
bootstrap *ARGS:
    uv run python scripts/bootstrap.py {{ARGS}}

# --- client ----------------------------------------------------------------

# Build the pip-installable client wheel.
build-client:
    uv build --package data-platform-client --out-dir dist

# Everything the client's contract test covers, on its own.
test-client:
    uv run pytest tests/test_client_contract.py tests/test_tokens.py

# --- frontend --------------------------------------------------------------

# Not yet: frontend/ is empty. See docs/ROADMAP.md.
dev:
    @echo "frontend/ is not built yet - the hub serves the legacy console."
    @echo "See docs/ROADMAP.md. Run 'just hub' for what exists today."

build:
    @echo "frontend/ is not built yet - see docs/ROADMAP.md."
