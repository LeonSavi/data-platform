"""The client.

    from dp_client import Hub
    hub = Hub()
    df = hub.sql("SELECT * FROM gold.mart_daily_nav")

A token resolves to exactly the person who created it, so this gives you the
same access as the web console and nothing more: the same schemas, the same
view permissions, the same read-only SQL guard. Tokens are read-only unless
write was granted when they were made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from dp_client.config import Config, load_config
from dp_client.errors import ConfigError, TransportError, from_status
from dp_client.frames import convert

__all__ = ["Hub"]

DEFAULT_TIMEOUT = 300.0


class Hub:
    """A connection to one data platform hub.

    :param url: e.g. ``https://data.internal``. Falls back to ``DP_HUB_URL``
        then ``~/.config/dp/config.toml``.
    :param token: an API token. Falls back to ``DP_HUB_TOKEN`` then the config
        file. Omit it entirely if the hub is reachable without auth.
    :param timeout: seconds. Generous by default, because an export of a
        million rows is a legitimate thing to ask for.
    :param verify: TLS verification. Pass a path to a corporate CA bundle if
        your organisation terminates TLS with its own root.
    :param allow_insecure: permit plain ``http://`` to a non-loopback host.
        Off by default - a bearer token over cleartext is a token you have
        given away.
    :param transport: a custom httpx transport, for callers that need to route
        requests themselves (a proxy, a retry policy, a test double).
    """

    def __init__(
        self,
        url: str | None = None,
        *,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        verify: bool | str | Path = True,
        allow_insecure: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        config = load_config()
        if url:
            config = Config(url=url, token=config.token)
        if token is not None:
            config.token = token

        self.url = config.require_url()
        self.token = config.token
        self._check_scheme(allow_insecure)

        headers = {"Accept": "application/json", "User-Agent": "dp-client/0.1"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        self._client = httpx.Client(
            base_url=self.url,
            headers=headers,
            timeout=timeout,
            verify=str(verify) if isinstance(verify, Path) else verify,
            transport=transport,
            follow_redirects=True,
        )

    def _check_scheme(self, allow_insecure: bool) -> None:
        parsed = urlparse(self.url)
        if parsed.scheme == "https" or allow_insecure:
            return
        if parsed.hostname in ("localhost", "127.0.0.1", "::1", "testserver"):
            return
        raise ConfigError(
            f"{self.url} is not https. A bearer token sent over cleartext is a "
            f"token you have given away. Pass allow_insecure=True only if you "
            f"genuinely mean it."
        )

    # -- plumbing ----------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise TransportError(f"Could not reach {self.url}: {exc}") from None

        if response.status_code >= 400:
            raise from_status(response.status_code, _message_from(response))
        return response

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._request(method, path, **kwargs).json()

    # -- catalog -----------------------------------------------------------

    def whoami(self) -> dict[str, Any]:
        """Who the hub thinks you are, and where you may write."""
        return self._json("GET", "/api/me")

    def catalog(self) -> dict[str, Any]:
        """The raw catalog payload: roots, schemas, tables, limits, formats."""
        return self._json("GET", "/api/catalog")

    def tables(self) -> Any:
        """Every table you can query, as a DataFrame."""
        import pandas as pd

        rows = [
            {
                "fqn": t["fqn"],
                "root": t.get("root", ""),
                "schema": t["schema"],
                "table": t["table"],
                "kind": t["kind"],
                "rows": t["rows"],
                "bytes": t["bytes"],
                "columns": len(t["columns"]),
            }
            for schema in self.catalog()["schemas"]
            for t in schema["tables"]
        ]
        return pd.DataFrame(rows)

    def schema(self, fqn: str) -> Any:
        """Columns and types for one table, as a DataFrame."""
        import pandas as pd

        for schema in self.catalog()["schemas"]:
            for table in schema["tables"]:
                if table["fqn"] == fqn:
                    return pd.DataFrame(table["columns"])
        raise KeyError(f"No table called {fqn}. Try hub.tables() to see what exists.")

    def refresh(self) -> dict[str, Any]:
        """Rescan the data folders. Picks up new files without a restart."""
        return self._json("POST", "/api/refresh")

    # -- querying ----------------------------------------------------------

    def sql(self, query: str, *, into: str = "pandas", limit: int | None = None) -> Any:
        """Run a read-only query and return the whole result.

        Goes over the Parquet export path rather than the JSON one, which is
        what makes types survive: a ``DECIMAL`` stays a ``DECIMAL``, a
        ``TIMESTAMP`` stays a timestamp. The JSON path would flatten both, and
        caps out far lower.

        ``into`` is one of ``pandas`` (default), ``polars``, ``arrow``,
        ``duckdb`` or ``rows``.
        """
        sql = query if limit is None else f"SELECT * FROM (\n{query}\n) AS _t LIMIT {int(limit)}"
        response = self._request("POST", "/api/export", json={"sql": sql, "format": "parquet"})
        return convert(response.content, into)

    def preview(self, query: str, *, limit: int = 100, into: str = "pandas") -> Any:
        """A quick look at the first rows, over the JSON endpoint.

        Cheaper than :meth:`sql` for small results, but types are flattened by
        JSON on the way - use :meth:`sql` when the numbers matter.
        """
        body = self._json("POST", "/api/query", json={"sql": query, "limit": limit})
        names = [c["name"] for c in body["columns"]]
        rows = [dict(zip(names, row, strict=True)) for row in body["rows"]]
        if into == "rows":
            return rows

        import pandas as pd

        return pd.DataFrame(rows, columns=names)

    def table(self, fqn: str, *, limit: int | None = None, into: str = "pandas") -> Any:
        """Everything in one table. Convenience for ``SELECT * FROM <fqn>``."""
        return self.sql(f"SELECT * FROM {fqn}", into=into, limit=limit)

    def download(self, query: str, path: str | Path, *, format: str | None = None) -> Path:
        """Stream a query straight to a file.

        The format is inferred from the extension when not given: ``.xlsx``,
        ``.csv``, ``.tsv``, ``.parquet``, ``.json``, ``.ndjson``, ``.md``.
        """
        target = Path(path)
        fmt = (format or target.suffix.lstrip(".") or "csv").lower()
        if fmt == "xls":
            fmt = "xlsx"

        target.parent.mkdir(parents=True, exist_ok=True)
        with self._client.stream(
            "POST", "/api/export", json={"sql": query, "format": fmt}
        ) as response:
            if response.status_code >= 400:
                response.read()
                raise from_status(response.status_code, _message_from(response))
            with target.open("wb") as fh:
                for chunk in response.iter_bytes(1 << 16):
                    fh.write(chunk)
        return target

    # -- views -------------------------------------------------------------

    def views(self) -> list[dict[str, Any]]:
        """Saved views you can see."""
        return self._json("GET", "/api/views")["views"]

    def save_view(self, schema: str, name: str, sql: str, description: str = "") -> dict[str, Any]:
        """Save a query as a view. Needs a token with the ``write`` scope.

        A view is stored SQL - it copies no data and creates no new place your
        organisation's data lives, which is why it is allowed and creating a
        table is not.
        """
        return self._json(
            "POST",
            "/api/views",
            json={"schema": schema, "name": name, "sql": sql, "description": description},
        )

    def delete_view(self, schema: str, name: str) -> dict[str, Any]:
        """Remove a view you own. Needs the ``write`` scope."""
        return self._json("DELETE", f"/api/views/{schema}/{name}")

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Hub:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        who = "with a token" if self.token else "anonymous"
        return f"Hub({self.url!r}, {who})"


def _message_from(response: httpx.Response) -> str:
    """Prefer the hub's own message - it is written for a person to read."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or response.reason_phrase).strip()[:500]
    if isinstance(body, dict):
        detail = body.get("error") or body.get("detail")
        if detail:
            return str(detail)[:2000]
    return str(body)[:500]
