# The Python client

A colleague installs one package and reads data from Python. Their token acts
as them: the same schemas, the same view permissions and the same read-only SQL
guard they have in the web console, and nothing more.

```python
from dp_client import Hub

hub = Hub()
df = hub.sql("SELECT * FROM gold.mart_daily_nav")  # -> pandas.DataFrame
```

## Install

One line in `~/.config/pip/pip.conf` (or `~/.config/uv/uv.toml`), once:

```ini
[global]
extra-index-url = https://__token__:<deploy-token>@gitlab.<org>/api/v4/groups/<group-id>/-/packages/pypi/simple
```

Then:

```bash
pip install data-platform-client              # pandas + arrow
pip install 'data-platform-client[polars]'    # adds polars
pip install 'data-platform-client[all]'       # adds polars and duckdb
```

Use a **group-level deploy token** with `read_package_registry` scope: one
credential for the whole division, rotatable, and not tied to anyone who might
leave.

> **Before the first publish**, read §1 of the plan: the distribution name must
> be org-namespaced *and* registered on public PyPI. `dp-client` is already
> taken there, and any name left unclaimed is a dependency-confusion hole — pip
> queries both indexes and installs the highest version it finds *anywhere*.

## Sign in

Create a token. It is shown once.

> There is **no token page in the console yet** ([`ROADMAP.md`](ROADMAP.md)), so today a token
> is created over the API by someone with a signed-in session:
>
> ```bash
> curl -X POST https://data.internal/api/tokens \
>   -H 'Content-Type: application/json' \
>   -d '{"name":"my-laptop"}'          # add "scopes":["write"] to allow saving views
> ```
>
> A token cannot create another token, so this step always needs a browser session.

```bash
dphub login                 # prompts for URL and token, stores 0600
dphub whoami
```

Or set `DP_HUB_URL` and `DP_HUB_TOKEN` — the environment wins over the saved
file, so a CI job can override a developer's login without touching their home
directory.

**Tokens are read-only by default.** Tick *write* at creation only if you need
to save views. A read-only token that leaks can read what you can read; it
cannot change anything, and it cannot issue itself a better token.

## Reading data

```python
hub.tables()  # everything you can query, as a DataFrame
hub.schema("gold.mart_daily_nav")  # columns and types
hub.sql("SELECT ...")  # the whole result
hub.sql("SELECT ...", into="polars")  # or "arrow", "duckdb", "rows"
hub.sql("SELECT ...", limit=1000)
hub.table("gold.mart_trade_summary")  # shorthand for SELECT *
hub.preview("SELECT ...", limit=100)  # fast path for a quick look
hub.download("SELECT ...", "out.xlsx")  # streamed to disk, format from the suffix
```

### `sql()` vs `preview()`

`sql()` goes over the Parquet export endpoint, so **types survive**: a
`DECIMAL(18,4)` arrives as a `Decimal`, a `TIMESTAMP` as a `Timestamp`.

`preview()` uses the JSON endpoint. It is quicker for a handful of rows, but
JSON flattens a `Decimal` into a float and a timestamp into a string. Use it to
look; use `sql()` when the numbers matter.

| | `preview()` | `sql()` |
| --- | --- | --- |
| Transport | JSON | Parquet |
| Row ceiling | 50,000 | 1,000,000 |
| Types | flattened | exact |

## Saving views

Needs a token with the `write` scope.

```python
hub.save_view(
    "user_sara",
    "equity_exposure",
    "SELECT * FROM gold.mart_exposure_by_asset_class WHERE asset_class = 'EQUITY'",
)
hub.views()
hub.delete_view("user_sara", "equity_exposure")
```

A view is stored SQL. It copies no data and creates no new place your
organisation's data lives, which is why it is allowed and creating a table is
not. See `docs/VIEWS.md`.

## Errors

Every failure is a typed exception carrying the hub's own message, because the
server already writes them for people to read.

| | |
| --- | --- |
| `AuthError` | token missing, malformed, expired or revoked — tells you to run `dphub login` |
| `ScopeError` | your token is read-only and this needs write |
| `QueryError` | the server refused the request; usually the SQL |
| `TransportError` | the hub could not be reached at all |
| `ConfigError` | no URL or token found |

```python
from dp_client import ScopeError

try:
    hub.save_view("scratch", "x", "SELECT 1 AS a")
except ScopeError as exc:
    print(exc)
# This API token is read-only, so it cannot save views. Create a new token
# with the 'write' scope if you need to.
```

## TLS

Verified by default, and plain `http://` to a remote host is **refused** — a
bearer token over cleartext is a token you have given away. Loopback is exempt
so local development is not a fight.

```python
hub = Hub("https://data.internal", verify="/etc/ssl/certs/corporate-ca.pem")
```

## Command line

```bash
dphub whoami
dphub tables
dphub views
dphub sql "SELECT * FROM gold.mart_daily_nav"
dphub sql "SELECT * FROM gold.mart_trade_summary" -o summary.xlsx
```

## Publishing a new version

Bump `version` in `packages/client/pyproject.toml`, then tag:

```bash
git tag client-v0.2.0 && git push origin client-v0.2.0
```

GitLab CI builds and publishes to the registry. It refuses to overwrite an
existing version, so a forgotten bump fails loudly rather than silently
shipping the old wheel.
