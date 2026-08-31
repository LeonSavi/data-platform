# View workspaces

The hub is used by a whole division, most of whom are not on the backend team.
They need somewhere to save their work. They do **not** need the ability to
create tables.

## Views, not tables

| | View | Table |
| --- | --- | --- |
| Copies data | no | yes |
| Costs storage | no | yes |
| Can go stale | no | yes |
| Creates a new place company data lives | **no** | **yes** |

That last row is the one that matters for a shared tool pointed at a work
share. A view is stored SQL and nothing else, so the answer to "where is this
data?" stays "in the source, exactly once".

## What a user gets

Everyone gets a **private schema** derived from their SSO username, plus the
**shared schemas** the backend team allocates in `DP_SHARED_VIEW_SCHEMAS`.

```
sara       -> user_sara          (private, hers alone)
              scratch, risk      (shared, allocated by you)
```

Saving is a separate endpoint from querying, deliberately:

```bash
curl -X POST http://localhost:8080/api/views \
  -H 'Content-Type: application/json' \
  -d '{"schema":"user_sara","name":"equity_exposure",
       "sql":"SELECT * FROM gold.mart_exposure_by_asset_class WHERE asset_class = '\''EQUITY'\''"}'
```

From then on `user_sara.equity_exposure` is a queryable relation like any
other, appears in the table rail, and survives restarts and catalog rebuilds.

## What is refused, and why

**`/api/query` never gained the ability to write.** The console's guard is
exactly as tight as it was before view workspaces existed. Saving a view is a
different endpoint whose payload is validated and *stored*, never executed as
DDL by the user. The SQL goes through the same `check_query` on the way in and
again on the way out, so a stored view can only ever be one read-only `SELECT`.

| Attempt | Result |
| --- | --- |
| `CREATE TABLE evil AS SELECT 1` as a view body | `'CREATE' is not allowed here.` |
| `COPY (...) TO 'out.parquet'` | refused by the same guard |
| Saving into `user_leonardo` as sara | `Your allocated spaces are: user_sara, scratch, risk.` |
| Saving into `gold` or `source` | refused - data roots are not workspaces |
| Overwriting someone else's view | refused - only the owner or an admin |
| `../../etc` as a schema name | refused - identifiers must match `^[a-z_][a-z0-9_]*$` |
| A view whose SQL does not run | refused - it is executed once before it is stored |

Deleting is owner-only, with `DP_ADMIN_USERS` able to clean up anything.

## Identity

The hub never handles credentials. A reverse proxy does SSO and passes the
username on `X-Forwarded-User`.

> **This header is only trustworthy if the proxy strips it from inbound
> requests.** If the hub is reachable directly, anyone can set it and become
> anyone. So trusting it is opt-in via `DP_TRUST_USER_HEADER=true`, and until
> you turn it on everyone is one anonymous user with no private schema and
> shared spaces only.

## On disk

One `.sql` file per view, so definitions are greppable, diffable and reviewable:

```
data/work/views/user_sara/equity_exposure.sql
```
```sql
-- owner: sara
-- description: Equity exposure by domicile
-- updated: 2026-08-27T08:42:11+00:00
SELECT * FROM gold.mart_exposure_by_asset_class WHERE asset_class = 'EQUITY'
```

They are registered into the catalog on every rebuild. A view whose underlying
table has gone away is reported against that view and skipped - one broken
definition never takes the catalog down for everybody else.

## Promotion to dbt

The workspace is an on-ramp, not a dead end. When a view proves useful:

```bash
curl -X POST http://localhost:8080/api/views/user_sara/equity_exposure/promote -d '{}'
```

returns a ready-to-review dbt model, with table references rewritten:

- a **gold** mart becomes `{{ ref('...') }}` - it is already a dbt model, and
  sourcing it would fork the lineage and let dbt schedule the two in the wrong
  order
- any other catalogued table becomes `{{ source('schema', 'table') }}`
- another saved view becomes `{{ ref('...') }}` under its promoted name
- anything unrecognised is listed in `unresolved` rather than guessed at

It returns the file content rather than writing it. Promoting into the pipeline
is a reviewed change, not something the console does behind your back.
