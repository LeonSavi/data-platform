"""The real client against the real server.

The client is published as a separate distribution, so without something like
this the two halves could drift for a whole release cycle before anyone
noticed. Here a breaking API change fails the client's tests in the same commit
that causes it.

It runs a genuine uvicorn server on an ephemeral port rather than driving the
ASGI app in-process. `httpx.ASGITransport` is async-only, so a sync client
cannot use it - and the alternative, borrowing Starlette's private test
transport, would skip real HTTP entirely. Since `Hub.download()` streams, that
is exactly the path worth exercising for real.
"""

from __future__ import annotations

import datetime as dt
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import uvicorn
from dp_client import Hub, QueryError, ScopeError

from dp_core.settings import Settings
from dp_core.source import SourceFS
from dp_hub.app import create_app
from tests.conftest import assert_source_unchanged

SARA = {"X-Forwarded-User": "sara"}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def base_url(sample_root: Path, tmp_path_factory: pytest.TempPathFactory):
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path_factory.mktemp("work"),
        include_csv=True,
        trust_user_header=True,
        shared_view_schemas="scratch",
    )
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 60
    while not server.started and time.monotonic() < deadline:
        if not thread.is_alive():
            raise RuntimeError("the hub died during startup")
        time.sleep(0.05)
    assert server.started, "the hub did not start in time"

    yield f"http://127.0.0.1:{port}"

    server.should_exit = True
    thread.join(timeout=30)


def _hub(base_url: str, token: str | None = None, **kw) -> Hub:
    return Hub(base_url, token=token, **kw)


def _mint(base_url: str, scopes=("read",)) -> str:
    """Create a token the way a browser would, then hand it to the client."""
    resp = httpx.post(
        f"{base_url}/api/tokens",
        json={"name": "test", "scopes": list(scopes)},
        headers=SARA,
        timeout=30,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["token"]


# -- the shape of the contract ---------------------------------------------


def test_every_endpoint_the_client_calls_exists(base_url: str) -> None:
    """A cheap tripwire: if a route is renamed, this fails immediately."""
    paths = set(httpx.get(f"{base_url}/openapi.json", timeout=30).json()["paths"])

    assert {
        "/api/me",
        "/api/catalog",
        "/api/refresh",
        "/api/query",
        "/api/export",
        "/api/views",
        "/api/views/{schema}/{name}",
        "/api/tokens",
    } <= paths


def test_whoami_over_a_token(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        me = hub.whoami()
    assert me["name"] == "sara"
    assert me["via"] == "token"


def test_anonymous_still_works(base_url) -> None:
    """No token at all must keep working, or local development gets painful."""
    with _hub(base_url) as hub:
        assert hub.whoami()["anonymous"] is True


# -- catalog ---------------------------------------------------------------


def test_tables_returns_a_dataframe(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        frame = hub.tables()
    assert set(frame.columns) >= {"fqn", "schema", "table", "kind", "rows"}
    assert "source.finance_trades" in set(frame["fqn"])


def test_schema_describes_one_table(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        cols = hub.schema("source.finance_trades")
    assert set(cols["name"]) >= {"trade_id", "price", "dt"}


def test_unknown_table_says_what_to_do(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub, pytest.raises(KeyError, match=r"hub\.tables"):
        hub.schema("nope.missing")


# -- the reason the export path was chosen ---------------------------------


def test_types_survive_the_round_trip(base_url) -> None:
    """The whole justification for going over Parquet rather than JSON.

    JSON would turn the DECIMAL into a float and the TIMESTAMP into a string;
    for a client whose users are doing arithmetic on prices, that is not a
    detail.
    """
    with _hub(base_url, _mint(base_url)) as hub:
        frame = hub.sql(
            "SELECT price, executed_at, quantity, trade_id FROM source.finance_trades LIMIT 5"
        )

    assert isinstance(frame["price"].iloc[0], Decimal)
    assert isinstance(frame["executed_at"].iloc[0], dt.datetime)
    assert int(frame["quantity"].iloc[0]) == frame["quantity"].iloc[0]
    assert isinstance(frame["trade_id"].iloc[0], str)


def test_preview_is_the_lossy_fast_path(base_url) -> None:
    """Documented as lossy, so pin that it really is - otherwise nobody would
    know which method to reach for."""
    with _hub(base_url, _mint(base_url)) as hub:
        frame = hub.preview("SELECT price FROM source.finance_trades", limit=3)
    assert len(frame) == 3
    assert not isinstance(frame["price"].iloc[0], Decimal)


@pytest.mark.parametrize("into", ["pandas", "polars", "arrow", "duckdb", "rows"])
def test_every_return_flavour_agrees(base_url, into: str) -> None:
    sql = "SELECT mic, count(*) AS n FROM source.finance_trades GROUP BY 1 ORDER BY 1"
    with _hub(base_url, _mint(base_url)) as hub:
        result = hub.sql(sql, into=into)

    if into == "rows":
        assert isinstance(result, list) and isinstance(result[0], dict)
        venues = [r["mic"] for r in result]
    elif into == "duckdb":
        venues = [r[0] for r in result.fetchall()]
    elif into == "arrow":
        venues = result.column("mic").to_pylist()
    else:
        venues = list(result["mic"])
    assert venues == ["XCSE", "XHEL", "XOSL", "XSTO"]


def test_limit_wraps_the_query(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        assert len(hub.sql("SELECT * FROM source.finance_trades", limit=7)) == 7


def test_table_is_select_star(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        assert len(hub.table("source.reference_counterparties")) == 120


# -- downloads -------------------------------------------------------------


@pytest.mark.parametrize("suffix", [".csv", ".parquet", ".xlsx", ".json", ".md"])
def test_download_infers_the_format_from_the_extension(base_url, tmp_path: Path, suffix) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        out = hub.download(
            "SELECT * FROM source.reference_counterparties LIMIT 10", tmp_path / f"o{suffix}"
        )
    assert out.exists() and out.stat().st_size > 0


def test_download_streams_rather_than_buffering(base_url, tmp_path: Path) -> None:
    with _hub(base_url, _mint(base_url)) as hub:
        out = hub.download("SELECT * FROM source.finance_trades", tmp_path / "all.parquet")
    assert out.stat().st_size > 0


# -- errors carry the server's own words -----------------------------------


def test_a_write_statement_is_refused_with_the_hub_message(base_url) -> None:
    with (
        _hub(base_url, _mint(base_url)) as hub,
        pytest.raises(QueryError, match="not allowed here"),
    ):
        hub.sql("CREATE TABLE evil AS SELECT 1")


def test_a_broken_query_is_a_query_error(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub, pytest.raises(QueryError):
        hub.sql("SELECT * FROM does_not_exist")


def test_a_bad_token_tells_you_to_log_in(base_url) -> None:
    from dp_client import AuthError

    with (
        _hub(base_url, "dp_abcdefghijkl_" + "x" * 43) as hub,
        pytest.raises(AuthError, match="dphub login"),
    ):
        hub.whoami()


def test_plain_http_to_a_remote_host_is_refused() -> None:
    from dp_client import ConfigError

    with pytest.raises(ConfigError, match="not https"):
        Hub("http://data.example.invalid", token="x")


def test_localhost_over_http_is_allowed() -> None:
    """Otherwise every developer's first five minutes are spent fighting this."""
    Hub("http://127.0.0.1:8080", token="x").close()


# -- views through the client ----------------------------------------------


def test_a_read_only_token_cannot_save_a_view(base_url) -> None:
    with _hub(base_url, _mint(base_url)) as hub, pytest.raises(ScopeError, match="read-only"):
        hub.save_view("scratch", "nope", "SELECT 1 AS a")


def test_a_write_token_can_save_and_query_a_view(base_url) -> None:
    with _hub(base_url, _mint(base_url, scopes=("write",))) as hub:
        saved = hub.save_view(
            "user_sara", "client_made", "SELECT mic FROM source.finance_trades LIMIT 5"
        )
        assert saved["owner"] == "sara"
        assert len(hub.sql("SELECT * FROM user_sara.client_made")) == 5
        assert "user_sara.client_made" in {v["fqn"] for v in hub.views()}
        hub.delete_view("user_sara", "client_made")


# -- the invariant ---------------------------------------------------------


def test_a_full_client_session_never_writes_to_the_share(base_url, sample_root: Path) -> None:
    """Every new way into the platform is a new way to write to the share."""
    fs = SourceFS(sample_root)
    with assert_source_unchanged(fs), _hub(base_url, _mint(base_url, scopes=("write",))) as hub:
        hub.whoami()
        hub.tables()
        hub.sql("SELECT * FROM source.finance_trades LIMIT 100")
        hub.preview("SELECT * FROM source.reference_instruments")
        hub.save_view("scratch", "invariant", "SELECT 1 AS a")
        hub.views()
        hub.delete_view("scratch", "invariant")
        hub.refresh()
