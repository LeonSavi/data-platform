"""View workspaces: what the division can and cannot do.

The rule being enforced: people outside the backend team may save **views** in
**allocated** schemas. They may not create tables, may not write anywhere else,
and may not weaken the console's read-only guard by going through this door.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dp_core.settings import Settings
from dp_core.source import SourceFS
from dp_hub.app import create_app
from dp_hub.identity import user_schema
from tests.conftest import assert_source_unchanged

ALICE = {"X-Forwarded-User": "alice"}
BOB = {"X-Forwarded-User": "bob"}
BOSS = {"X-Forwarded-User": "boss"}


@pytest.fixture
def client(sample_root: Path, tmp_path: Path):
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path / "work",
        include_csv=True,
        trust_user_header=True,
        shared_view_schemas="scratch,risk",
        admin_users="boss",
    )
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def untrusting_client(sample_root: Path, tmp_path: Path):
    """The default posture: no proxy, so no identity, so no private space."""
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path / "work2",
        include_csv=True,
        trust_user_header=False,
        shared_view_schemas="scratch",
    )
    with TestClient(create_app(settings)) as c:
        yield c


def make(client: TestClient, headers: dict, schema: str, name: str, sql: str, **kw):
    return client.post(
        "/api/views",
        json={"schema": schema, "name": name, "sql": sql, **kw},
        headers=headers,
    )


# -- identity --------------------------------------------------------------


def test_identity_comes_from_the_proxy_header(client: TestClient) -> None:
    me = client.get("/api/me", headers=ALICE).json()
    assert me["name"] == "alice"
    assert me["anonymous"] is False
    assert me["private_schema"] == "user_alice"
    assert me["writable_schemas"] == ["user_alice", "scratch", "risk"]


def test_header_is_ignored_unless_explicitly_trusted(untrusting_client: TestClient) -> None:
    """Anyone can set a header. Without a proxy stripping it, it means nothing."""
    me = untrusting_client.get("/api/me", headers={"X-Forwarded-User": "admin"}).json()
    assert me["anonymous"] is True
    assert me["name"] == "anonymous"
    assert me["private_schema"] is None
    assert me["trusting_header"] is False


def test_admins_are_configured_not_claimed(client: TestClient) -> None:
    assert client.get("/api/me", headers=BOSS).json()["admin"] is True
    assert client.get("/api/me", headers=ALICE).json()["admin"] is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("alice", "user_alice"),
        ("leonardo.saviane@example.com", "user_leonardo_saviane_example_com"),
        ("CORP\\lsaviane", "user_corp_lsaviane"),
    ],
)
def test_usernames_become_safe_schema_names(raw: str, expected: str) -> None:
    assert user_schema(raw) == expected


# -- the happy path --------------------------------------------------------


def test_save_a_view_and_query_it(client: TestClient) -> None:
    resp = make(
        client,
        ALICE,
        "user_alice",
        "big_trades",
        "SELECT trade_id, mic, price FROM source.finance_trades WHERE price > 50",
        description="Trades above 50",
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["fqn"] == "user_alice.big_trades"
    assert resp.json()["owner"] == "alice"

    # it is now a real, queryable relation
    body = client.post(
        "/api/query", json={"sql": "SELECT count(*) FROM user_alice.big_trades"}
    ).json()
    assert body["rows"][0][0] > 0

    # and it shows up in the catalog like anything else
    cat = client.get("/api/catalog").json()
    assert "user_alice.big_trades" in {t["fqn"] for s in cat["schemas"] for t in s["tables"]}


def test_views_survive_a_catalog_rebuild(client: TestClient) -> None:
    make(
        client,
        ALICE,
        "scratch",
        "venues",
        "SELECT mic, count(*) n FROM source.finance_trades GROUP BY 1",
    )
    client.post("/api/refresh")
    body = client.post("/api/query", json={"sql": "SELECT * FROM scratch.venues"}).json()
    assert body["row_count"] == 4


def test_a_view_can_select_from_another_view(client: TestClient) -> None:
    make(client, ALICE, "scratch", "base", "SELECT mic, price FROM source.finance_trades")
    r = make(
        client,
        ALICE,
        "scratch",
        "derived",
        "SELECT mic, round(avg(price),2) px FROM scratch.base GROUP BY 1",
    )
    assert r.status_code == 201
    body = client.post("/api/query", json={"sql": "SELECT * FROM scratch.derived"}).json()
    assert body["row_count"] == 4


def test_listing_shows_ownership_and_delete_rights(client: TestClient) -> None:
    make(client, ALICE, "scratch", "alices_view", "SELECT 1 AS a")
    rows = {v["fqn"]: v for v in client.get("/api/views", headers=BOB).json()["views"]}
    assert rows["scratch.alices_view"]["owner"] == "alice"
    assert rows["scratch.alices_view"]["can_delete"] is False
    assert client.get("/api/views", headers=BOSS).json()["views"][0]["can_delete"] is True


# -- what the division cannot do -------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE evil AS SELECT 1",
        "COPY (SELECT 1) TO 'out.parquet'",
        "ATTACH 'other.duckdb'",
        "DROP TABLE source.finance_trades",
        "INSERT INTO t VALUES (1)",
        "SELECT 1; DROP TABLE t",
        "PRAGMA database_list",
    ],
)
def test_a_view_cannot_smuggle_a_write_past_the_guard(client: TestClient, sql: str) -> None:
    """The stored SQL goes through exactly the same check_query as the console."""
    assert make(client, ALICE, "user_alice", "sneaky", sql).status_code == 400


def test_cannot_write_into_another_users_private_space(client: TestClient) -> None:
    resp = make(client, BOB, "user_alice", "intruder", "SELECT 1 AS a")
    assert resp.status_code == 400
    assert "allocated spaces" in resp.json()["error"]


def test_cannot_write_into_an_unallocated_schema(client: TestClient) -> None:
    resp = make(client, ALICE, "finance", "nope", "SELECT 1 AS a")
    assert resp.status_code == 400


def test_cannot_shadow_a_data_root(client: TestClient) -> None:
    """'source' is where real data lives; a view there would be confusing at best."""
    resp = make(client, ALICE, "source", "fake_trades", "SELECT 1 AS a")
    assert resp.status_code == 400


def test_anonymous_users_have_no_private_space(untrusting_client: TestClient) -> None:
    resp = make(untrusting_client, ALICE, "user_alice", "x", "SELECT 1 AS a")
    assert resp.status_code == 400
    # but the shared space still works
    assert make(untrusting_client, ALICE, "scratch", "x", "SELECT 1 AS a").status_code == 201


@pytest.mark.parametrize(
    ("schema", "name"),
    [
        ("../../etc", "passwd"),
        ("scratch", "../../../evil"),
        ("scratch", "has space"),
        ("scratch", "Robert'); DROP TABLE--"),
        ("", "x"),
        ("scratch", ""),
    ],
)
def test_path_traversal_and_bad_identifiers_are_refused(
    client: TestClient, schema: str, name: str
) -> None:
    assert make(client, ALICE, schema, name, "SELECT 1 AS a").status_code in (400, 422)


def test_a_view_that_does_not_run_is_not_saved(client: TestClient) -> None:
    resp = make(client, ALICE, "scratch", "broken", "SELECT * FROM does_not_exist")
    assert resp.status_code == 400
    assert client.get("/api/views/scratch/broken").status_code == 400


def test_cannot_overwrite_someone_elses_view(client: TestClient) -> None:
    make(client, ALICE, "scratch", "shared_thing", "SELECT 1 AS a")
    resp = make(client, BOB, "scratch", "shared_thing", "SELECT 2 AS a")
    assert resp.status_code == 400
    assert "belongs to alice" in resp.json()["error"]


def test_owner_can_update_their_own_view(client: TestClient) -> None:
    make(client, ALICE, "scratch", "mine", "SELECT 1 AS a")
    assert make(client, ALICE, "scratch", "mine", "SELECT 2 AS a").status_code == 201
    body = client.post("/api/query", json={"sql": "SELECT * FROM scratch.mine"}).json()
    assert body["rows"][0][0] == 2


# -- deletion --------------------------------------------------------------


def test_only_the_owner_or_an_admin_can_delete(client: TestClient) -> None:
    make(client, ALICE, "scratch", "doomed", "SELECT 1 AS a")
    assert client.delete("/api/views/scratch/doomed", headers=BOB).status_code == 400
    assert client.delete("/api/views/scratch/doomed", headers=BOSS).status_code == 200
    assert client.get("/api/views/scratch/doomed").status_code == 400


def test_deleting_removes_it_from_the_catalog(client: TestClient) -> None:
    make(client, ALICE, "scratch", "temporary", "SELECT 1 AS a")
    client.delete("/api/views/scratch/temporary", headers=ALICE)
    assert (
        client.post("/api/query", json={"sql": "SELECT * FROM scratch.temporary"}).status_code
        == 400
    )


# -- promotion to dbt ------------------------------------------------------


def test_promote_rewrites_tables_as_dbt_sources(client: TestClient) -> None:
    make(
        client,
        ALICE,
        "scratch",
        "venue_summary",
        "SELECT mic, count(*) AS n FROM source.finance_trades GROUP BY 1",
        description="Trade count by venue",
    )
    model = client.post("/api/views/scratch/venue_summary/promote").json()

    assert "{{ source('source', 'finance_trades') }}" in model["sql"]
    assert "config(materialized='external')" in model["sql"]
    assert model["sources_used"] == ["source.finance_trades"]
    assert model["unresolved"] == []
    assert model["path"] == "packages/transform/models/marts/venue_summary.sql"
    assert "- name: mic" in model["schema_yml"]
    assert "Original author: alice" in model["sql"]


def test_promote_uses_ref_for_other_views(client: TestClient) -> None:
    make(client, ALICE, "scratch", "upstream", "SELECT mic, price FROM source.finance_trades")
    make(
        client,
        ALICE,
        "scratch",
        "downstream",
        "SELECT mic, avg(price) px FROM scratch.upstream GROUP BY 1",
    )
    model = client.post("/api/views/scratch/downstream/promote").json()
    assert "{{ ref('upstream') }}" in model["sql"]
    assert model["refs_used"] == ["upstream"]


# -- the invariant that must never break -----------------------------------


def test_the_whole_view_workflow_never_writes_to_the_share(
    client: TestClient, sample_root: Path
) -> None:
    fs = SourceFS(sample_root)
    with assert_source_unchanged(fs):
        make(client, ALICE, "user_alice", "w1", "SELECT * FROM source.finance_trades LIMIT 10")
        make(client, ALICE, "scratch", "w2", "SELECT * FROM source.reference_instruments")
        client.get("/api/views", headers=ALICE)
        client.post("/api/views/scratch/w2/promote")
        client.post("/api/refresh")
        client.delete("/api/views/scratch/w2", headers=ALICE)


def test_promote_refs_gold_marts_rather_than_sourcing_them(
    sample_root: Path, tmp_path: Path
) -> None:
    """A view built on a gold mart must ref() it, not source() it.

    Gold marts are dbt models. Referencing one as a source would fork the
    lineage and let dbt schedule the promoted model before the mart it reads.
    """
    from dp_hub.promote import to_dbt_model

    model = to_dbt_model(
        name="equity_only",
        sql="SELECT * FROM gold.mart_exposure_by_asset_class WHERE asset_class = 'EQUITY'",
        description="",
        owner="sara",
        columns=[{"name": "asset_class", "type": "VARCHAR"}],
        catalog_fqns={"gold.mart_exposure_by_asset_class", "source.finance_trades"},
        view_names={},
    )
    assert "{{ ref('mart_exposure_by_asset_class') }}" in model.sql
    assert "source('gold'" not in model.sql
    assert model.refs_used == ["mart_exposure_by_asset_class"]
    assert model.sources_used == []
