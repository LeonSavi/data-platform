# Demo

A ten-minute tour of what the hub does today, against synthetic data. Nothing
here touches a real share.

## Start it

```bash
just seed          # once - generates the synthetic sample share
just hub           # http://127.0.0.1:8080
```

Stop it with `Ctrl-C`. If you started it detached, `pkill -f dp-hub`.

## What you are looking at

The header names the three roots the catalog scanned: **source · bronze ·
gold**. Only `source` has anything in it — bronze and gold fill up once the
Dagster pipeline runs (`just pipeline`).

The left rail is one row per table. The coloured ticks under each name are its
columns, one tick per column, coloured by type family — teal for text, blue for
numbers, orange for dates. It is a shape you learn to read at a glance: a table
that is mostly orange is a time series, mostly teal is reference data.

| Table | Rows | Why it is interesting |
| --- | --- | --- |
| `source.finance_trades` | 5,000 | Hive-partitioned across three `dt=` folders, read as **one** table with `dt` as a real column |
| `source.finance_positions` | 4,000 | Has nulls in `market_value`, so you can see null rendering |
| `source.reference_instruments` | 4,000 | Joins to both of the above on `isin` |
| `source.reference_counterparties` | 120 | A loose **CSV**, sitting alongside the Parquet as if nothing happened |

## Try these

Paste into the editor and press **⌘/Ctrl + Enter** (or click **Run**).

**The partitioned dataset reads as one table.** Three folders on disk, one
table in SQL, and `dt` is queryable:

```sql
SELECT dt, mic, count(*) AS n, round(avg(price), 2) AS avg_px
FROM source.finance_trades
GROUP BY 1, 2
ORDER BY 1, 2
```

**Full DuckDB, not a toy subset.** Window functions and `QUALIFY`:

```sql
SELECT trade_id, mic, price,
       row_number() OVER (PARTITION BY mic ORDER BY price DESC) AS rnk
FROM source.finance_trades
QUALIFY rnk <= 3
ORDER BY mic, rnk
```

**Parquet joined to CSV, no ingestion step.** Neither file was loaded into
anything — DuckDB reads both in place:

```sql
SELECT i.asset_class, i.domicile,
       count(*) AS positions,
       round(sum(p.market_value), 2) AS market_value
FROM source.finance_positions p
JOIN source.reference_instruments i USING (isin)
GROUP BY 1, 2
ORDER BY 4 DESC
```

**Nulls are shown, not hidden:**

```sql
SELECT count(*) AS total,
       count(market_value) AS present,
       count(*) - count(market_value) AS missing
FROM source.finance_positions
```

## Things worth clicking

- **Highlight part of a query and only that part runs.** Keep a scratch area
  below your working query and run pieces of a CTE chain in isolation, the way
  you would in DBeaver.
- **Click a column** in the left rail to insert its name at the cursor, quoted
  if it needs to be. Type in the filter box (or press `/`) to search table
  *and* column names.
- **Download** re-runs the query server-side and streams the *whole* result to
  disk — not the 1,000 rows the grid is showing. Seven formats; the Excel one
  is a real `.xlsx` with a frozen bold header and autofilter on, written
  without `openpyxl`.
- **Copy** puts the visible grid on the clipboard as TSV, which pastes into
  Excel as proper cells.
- **Recent** holds your last 25 queries, in browser local storage — it never
  reaches the server, so one analyst's history is invisible to another.

## Try to break the read-only rule

This is the part worth demonstrating to anyone who has to sign off on pointing
this at a real share. Every one of these is refused, with a message that
explains itself:

```sql
COPY (SELECT * FROM source.finance_trades) TO 'exfiltrate.parquet'
DROP TABLE source.finance_trades
ATTACH 'somewhere-else.duckdb'
INSTALL httpfs
SELECT 1; DELETE FROM source.finance_positions
```

And this one **works**, which is the bit that shows the guard is not just
grepping for scary words — string literals and comments are blanked before any
keyword check happens:

```sql
SELECT 'drop table' AS this_is_fine
```

The guard is only the fourth of five layers. Underneath it the DuckDB
connection is opened `read_only=True`, so even a bypass hits an engine that
cannot write. See `docs/ARCHITECTURE.md`.

## Drive it from the shell

The same export pipeline over `curl`, for scripts and scheduled jobs:

```bash
curl -sG 'http://127.0.0.1:8080/api/export' \
  --data-urlencode 'sql=SELECT * FROM source.finance_trades WHERE mic = $$XOSL$$' \
  --data-urlencode 'format=parquet' -o trades.parquet
```

Interactive API docs are at **http://127.0.0.1:8080/docs** — that is FastAPI's
generated OpenAPI, and it is what the frontend's TypeScript types will be
generated from in Phase 2.

## Watch the backend run

```bash
just install-all      # dagster + dbt, once
just pipeline         # run it headless
just dagster          # then open http://127.0.0.1:3000
```

`just pipeline` runs the whole thing: eight extract assets read the share and
land bronze Parquet, then dbt builds seven staging views, three intermediate
tables and five marts, running 49 data tests along the way. The shape of it is
the diagram in [`ARCHITECTURE.md`](ARCHITECTURE.md#data-flow).

In the Dagster UI, **Catalog → mart_daily_nav → Lineage → Upstream → All** is
the picture worth looking at:

```
extract                    staging                 marts
  bronze_emails   ──►  stg_emails    ──┐
                                       ├──►  mart_daily_nav
  bronze_trades   ──►  stg_trades    ──┘
  (Python, Parquet)    (DuckDB, dbt)        (DuckDB, dbt)
```

Python extract assets and dbt models are **one connected graph**, not two.
That is the `BronzeSourceTranslator` in `packages/pipelines/.../dbt.py` mapping
each dbt source onto the Dagster asset that produces it - without it, Dagster
would invent a second unrelated node for the same data and the DAG would lie.

`mart_daily_nav` is the model that shows the point of the whole pipeline: a NAV
figure parsed out of an `.eml` body, joined to that day's traded notional out
of a Parquet file, in one row.

```sql
SELECT * FROM gold.mart_daily_nav ORDER BY nav_date
```

Note the last row. `2026-08-04` has `status = 'undecodable'` and a null NAV -
that is the deliberately corrupt mail being quarantined rather than crashing
the run, so the counts still reconcile. Python's email parser silently discards
invalid base64 and returns a short "successful" decode, so the encoding has to
be validated explicitly; see `docs/incidents/PLAYBOOK.md`.

## Watch the folder trigger fire

**Automation → source_share_sensor → turn it on.** Then drop a file into
`data/sample_source/` and watch it pick the change up within
`DP_SENSOR_INTERVAL` seconds.

It polls rather than using inotify, because filesystem events do not propagate
across drvfs/9p for Windows drives under WSL - a watcher looks like it works
and then silently misses files. And it waits for a file to show the same
`(size, mtime)` on **two consecutive polls** before ingesting it, because a
file still being copied onto a share is readable and truncated, and reading
half of one produces a successful run with a wrong answer.

## Save a view

Views are what the division gets; tables are what it does not. See
`docs/VIEWS.md` for the full model.

```bash
just demo    # the hub with view workspaces on

curl -X POST http://localhost:8080/api/views \
  -H 'Content-Type: application/json' -H 'X-Forwarded-User: sara' \
  -d '{"schema":"user_sara","name":"equity_exposure",
       "sql":"SELECT * FROM gold.mart_exposure_by_asset_class WHERE asset_class = '"'"'EQUITY'"'"'"}'
```

Then `SELECT * FROM user_sara.equity_exposure` works in the console like any
other table. Try to save `CREATE TABLE evil AS SELECT 1` as a view body, or to
write into someone else's schema, and both are refused.

## Turn the assistant on

It is off by default and the UI says so. It takes any OpenAI-compatible
endpoint. Only the **schema** is ever sent — table names, column names, types,
row counts — never a row value. What it writes lands in a draft box; you press
**Put in editor**, and it still has to clear the same read-only guard.

With a local model (nothing leaves the machine):

```bash
DP_LLM_BASE=http://127.0.0.1:11434/v1 DP_LLM_MODEL=qwen2.5-coder:14b just hub
```

Or through the OpenRouter key already in your Hermes config — note this does
send the synthetic schema to a third party, which is fine for fake data and is
a decision to make deliberately for real data:

```bash
set -a; . ~/.hermes/.env; set +a
DP_LLM_BASE=https://openrouter.ai/api/v1 \
DP_LLM_MODEL=qwen/qwen-2.5-coder-32b-instruct \
DP_LLM_KEY="$OPENROUTER_API_KEY" \
just hub
```

Then click **Ask** and try: *"which MIC had the highest average trade price on
2 August?"* or *"how much market value is in restricted instruments?"*

## Prove it never wrote anything

After clicking around for as long as you like:

```bash
just test
```

`tests/test_hub.py::test_serving_the_whole_api_never_writes_to_the_share`
hashes every file in the share, exercises the entire API including all seven
export formats, hashes again, and fails on any difference. It is the one that matters.
