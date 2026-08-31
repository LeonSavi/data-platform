"""API tokens: the only way a script gets in.

The properties being defended, in rough order of how much damage their absence
would do:

1. A token cannot mint another token, so a leaked read-only credential can
   never widen its own scope or extend its own life.
2. Tokens are read-only unless write was granted explicitly at creation.
3. A token acts as its owner and no one else - same schemas, same ownership.
4. The secret is never readable after creation.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dp_core.settings import Settings
from dp_hub.app import create_app
from dp_hub.tokens import DEFAULT_EXPIRY_DAYS, MAX_EXPIRY_DAYS, TokenError, TokenStore

SARA = {"X-Forwarded-User": "sara"}
LEO = {"X-Forwarded-User": "leonardo"}


@pytest.fixture
def client(sample_root: Path, tmp_path: Path):
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path / "work",
        include_csv=True,
        trust_user_header=True,
        shared_view_schemas="scratch,risk",
        admin_users="leonardo",
    )
    with TestClient(create_app(settings)) as c:
        yield c


def mint(client: TestClient, headers: dict, **body) -> dict:
    body.setdefault("name", "test")
    resp = client.post("/api/tokens", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# -- the store on its own --------------------------------------------------


def test_secret_is_not_recoverable_from_the_record(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="laptop")
    stored = store.get(issued.record.prefix)

    assert stored is not None
    assert issued.secret not in str(stored.to_json())
    assert "hash" not in stored.as_public_json()


def test_verify_rejects_a_tampered_secret(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="laptop")
    tampered = issued.secret[:-1] + ("A" if issued.secret[-1] != "A" else "B")

    with pytest.raises(TokenError):
        store.verify(tampered)


def test_failures_do_not_reveal_whether_a_prefix_exists(tmp_path: Path) -> None:
    """Different messages here would let someone enumerate live prefixes."""
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="laptop")
    wrong_secret = f"dp_{issued.record.prefix}_{'x' * 43}"
    no_such = f"dp_{'a' * 12}_{'x' * 43}"

    messages = []
    for candidate in (wrong_secret, no_such):
        with pytest.raises(TokenError) as caught:
            store.verify(candidate)
        messages.append(str(caught.value))
    assert messages[0] == messages[1]


def test_write_implies_read(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="rw", scopes=["write"])
    assert set(issued.record.scopes) == {"read", "write"}


def test_unknown_scope_is_refused(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    with pytest.raises(TokenError, match="Unknown scope"):
        store.issue(owner="sara", name="x", scopes=["admin"])


def test_expiry_bounds(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    with pytest.raises(TokenError):
        store.issue(owner="sara", name="x", expires_days=0)
    with pytest.raises(TokenError):
        store.issue(owner="sara", name="x", expires_days=MAX_EXPIRY_DAYS + 1)


def test_an_expired_token_is_refused(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="old")
    record = store.get(issued.record.prefix)
    assert record is not None
    record.expires_at = time.time() - 1
    store._write(record)

    with pytest.raises(TokenError, match="expired"):
        store.verify(issued.secret)


def test_last_used_is_not_written_on_every_call(tmp_path: Path) -> None:
    """A file write per request would sit on the hot path of every query."""
    store = TokenStore(tmp_path / "tokens")
    issued = store.issue(owner="sara", name="x")
    store.verify(issued.secret)
    first = store.get(issued.record.prefix).last_used_at
    store.verify(issued.secret)
    assert store.get(issued.record.prefix).last_used_at == first


# -- through the API -------------------------------------------------------


def test_a_token_authenticates_a_script(client: TestClient) -> None:
    token = mint(client, SARA)["token"]

    me = client.get("/api/me", headers=bearer(token)).json()
    assert me["name"] == "sara"
    assert me["via"] == "token"
    assert me["anonymous"] is False
    assert me["private_schema"] == "user_sara"


def test_a_token_can_query_and_export(client: TestClient) -> None:
    token = mint(client, SARA)["token"]
    sql = "SELECT count(*) FROM source.finance_trades"

    assert client.post("/api/query", json={"sql": sql}, headers=bearer(token)).status_code == 200
    export = client.post(
        "/api/export", json={"sql": sql, "format": "parquet"}, headers=bearer(token)
    )
    assert export.status_code == 200


def test_the_secret_is_shown_once_and_never_listed(client: TestClient) -> None:
    issued = mint(client, SARA)
    assert issued["token"].startswith("dp_")

    listing = client.get("/api/tokens", headers=SARA).json()["tokens"]
    assert len(listing) == 1
    assert issued["token"] not in str(listing)
    assert "hash" not in str(listing)


def test_default_expiry_is_applied(client: TestClient) -> None:
    issued = mint(client, SARA)
    lifetime_days = (issued["expires_at"] - issued["created_at"]) / 86400
    assert round(lifetime_days) == DEFAULT_EXPIRY_DAYS


# -- scopes ----------------------------------------------------------------


def test_tokens_are_read_only_by_default(client: TestClient) -> None:
    token = mint(client, SARA)["token"]
    assert client.get("/api/me", headers=bearer(token)).json()["scopes"] == ["read"]

    resp = client.post(
        "/api/views",
        json={"schema": "scratch", "name": "nope", "sql": "SELECT 1 AS a"},
        headers=bearer(token),
    )
    assert resp.status_code == 403
    assert "read-only" in resp.json()["error"]


def test_a_write_scoped_token_can_save_a_view(client: TestClient) -> None:
    token = mint(client, SARA, scopes=["write"])["token"]

    resp = client.post(
        "/api/views",
        json={"schema": "user_sara", "name": "mine", "sql": "SELECT 1 AS a"},
        headers=bearer(token),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["owner"] == "sara"


def test_a_read_only_token_cannot_delete(client: TestClient) -> None:
    writer = mint(client, SARA, scopes=["write"])["token"]
    client.post(
        "/api/views",
        json={"schema": "scratch", "name": "doomed", "sql": "SELECT 1 AS a"},
        headers=bearer(writer),
    )
    reader = mint(client, SARA)["token"]
    resp = client.delete("/api/views/scratch/doomed", headers=bearer(reader))
    assert resp.status_code == 403
    assert "read-only" in resp.json()["error"]


def test_a_read_only_token_reports_what_it_is_missing(client: TestClient) -> None:
    """Not just 'you have nowhere to write' - it should say why."""
    token = mint(client, SARA)["token"]
    me = client.get("/api/me", headers=bearer(token)).json()
    assert me["writable_schemas"] == []
    assert me["allocated_schemas"] == ["user_sara", "scratch", "risk"]


# -- the escalation guards -------------------------------------------------


def test_a_token_cannot_mint_another_token(client: TestClient) -> None:
    """The guard that makes the read-only default mean something."""
    token = mint(client, SARA, scopes=["write"])["token"]

    resp = client.post("/api/tokens", json={"name": "escalated"}, headers=bearer(token))
    assert resp.status_code == 401
    assert "cannot create another token" in resp.json()["error"]


def test_a_token_acts_only_as_its_owner(client: TestClient) -> None:
    token = mint(client, SARA, scopes=["write"])["token"]

    resp = client.post(
        "/api/views",
        json={"schema": "user_leonardo", "name": "intruder", "sql": "SELECT 1 AS a"},
        headers=bearer(token),
    )
    assert resp.status_code == 400
    assert "allocated spaces" in resp.json()["error"]


def test_a_token_still_cannot_create_a_table(client: TestClient) -> None:
    """The read-only SQL guard is unchanged by any of this."""
    token = mint(client, SARA, scopes=["write"])["token"]
    resp = client.post(
        "/api/query",
        json={"sql": "CREATE TABLE evil AS SELECT 1"},
        headers=bearer(token),
    )
    assert resp.status_code == 400
    assert "not allowed here" in resp.json()["error"]


def test_a_bearer_token_beats_the_proxy_header(client: TestClient) -> None:
    """Behind SSO the proxy sets the header on every request, including API
    calls. If the header won, a token holder would silently inherit whatever
    browser session happened to be attached."""
    token = mint(client, SARA)["token"]
    headers = {**LEO, **bearer(token)}
    assert client.get("/api/me", headers=headers).json()["name"] == "sara"


# -- revocation ------------------------------------------------------------


def test_revoking_a_token_kills_it_immediately(client: TestClient) -> None:
    issued = mint(client, SARA)
    token = issued["token"]
    assert client.get("/api/me", headers=bearer(token)).status_code == 200

    assert client.delete(f"/api/tokens/{issued['prefix']}", headers=SARA).status_code == 200

    resp = client.get("/api/me", headers=bearer(token))
    assert resp.status_code == 401
    assert "revoked" in resp.json()["error"]
    assert resp.headers["www-authenticate"].startswith("Bearer")


def test_you_cannot_revoke_someone_elses_token(client: TestClient) -> None:
    issued = mint(client, SARA)
    resp = client.delete(f"/api/tokens/{issued['prefix']}", headers={"X-Forwarded-User": "bob"})
    assert resp.status_code == 400
    assert "someone else" in resp.json()["error"]


def test_an_admin_can_revoke_anyones_token(client: TestClient) -> None:
    issued = mint(client, SARA)
    assert client.delete(f"/api/tokens/{issued['prefix']}", headers=LEO).status_code == 200


def test_a_revoked_record_is_kept_for_the_audit_trail(client: TestClient) -> None:
    issued = mint(client, SARA)
    client.delete(f"/api/tokens/{issued['prefix']}", headers=SARA)

    listing = client.get("/api/tokens", headers=SARA).json()["tokens"]
    assert len(listing) == 1
    assert listing[0]["revoked"] is True


# -- bad credentials -------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["Bearer nonsense", "Bearer dp_short_x", "Bearer dp_abcdefghijkl_" + "x" * 43, "Bearer "],
)
def test_a_bad_token_is_a_401_with_a_challenge(client: TestClient, value: str) -> None:
    resp = client.get("/api/me", headers={"Authorization": value})
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"].startswith("Bearer")
    assert "error" in resp.json()


def test_no_credential_at_all_is_still_anonymous_not_401(client: TestClient) -> None:
    """Browsing without signing in must keep working - the console relies on it."""
    me = client.get("/api/me").json()
    assert me["anonymous"] is True
    assert me["via"] == "anonymous"
