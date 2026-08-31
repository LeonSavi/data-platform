"""Rescanning must not freeze the console.

A rescan used to hold the catalog lock while closing the read connection.
``close()`` waits for in-flight cursors, so one click on "rescan folder" parked
every subsequent query behind the longest running one - and, because the same
lock delayed the timeout timer's ``interrupt()``, it also defeated the query
timeout it was supposed to enforce.

Views make this sharper than it looks: saving a view triggers a refresh, so on
a division-wide console a rescan is not a rare admin action, it is something
that happens whenever a colleague presses Save.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dp_core.settings import Settings
from dp_hub.app import create_app

# Reliably ~5s of real work on the shared read connection. A cross join over
# the 200-row fixture finishes in ~0.3s, which is too quick to overlap a rescan
# and would make every test below pass vacuously.
SLOW_SQL = "SELECT max(hash(i)) FROM range(1500000000) t(i)"
FAST_SQL = "SELECT count(*) FROM source.reference_counterparties"


@pytest.fixture
def client(sample_root: Path, tmp_path: Path):
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path / "work",
        include_csv=True,
        query_timeout=30,
    )
    with TestClient(create_app(settings)) as c:
        yield c


def _in_background(fn):
    box: dict = {}

    def run():
        try:
            box["result"] = fn()
        except Exception as exc:
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def _start_slow_query(client: TestClient):
    """Start SLOW_SQL and return once it is genuinely in flight."""
    thread, box = _in_background(
        lambda: client.post("/api/query", json={"sql": SLOW_SQL, "limit": 5})
    )
    time.sleep(1.5)
    assert thread.is_alive(), (
        "the background query finished before the overlap could be measured - "
        "these tests would pass vacuously"
    )
    return thread, box


def test_refresh_does_not_wait_for_an_in_flight_query(client: TestClient) -> None:
    thread, box = _start_slow_query(client)

    started = time.perf_counter()
    resp = client.post("/api/refresh")
    elapsed = time.perf_counter() - started

    assert resp.status_code == 200
    assert thread.is_alive(), "query ended during the rescan; overlap not proven"
    assert elapsed < 2.0, f"rescan blocked for {elapsed:.1f}s behind a running query"
    thread.join(timeout=90)
    assert "error" not in box


def test_queries_keep_working_during_a_rescan(client: TestClient) -> None:
    """A trivial SELECT used to sit for ~28s waiting on the catalog lock."""
    thread, _ = _start_slow_query(client)
    refresh_thread, _ = _in_background(lambda: client.post("/api/refresh"))
    time.sleep(0.3)

    started = time.perf_counter()
    resp = client.post("/api/query", json={"sql": FAST_SQL})
    elapsed = time.perf_counter() - started

    assert resp.status_code == 200, resp.text
    assert resp.json()["rows"][0][0] == 120
    assert thread.is_alive(), "slow query ended too early; overlap not proven"
    assert elapsed < 2.0, f"a trivial query took {elapsed:.1f}s during a rescan"
    refresh_thread.join(timeout=60)
    thread.join(timeout=90)


def test_a_rescan_does_not_break_the_query_it_overlaps(client: TestClient) -> None:
    """Retiring a connection under a running cursor produced a raw DuckDB
    'No open result set' error. The old generation must stay readable until
    its last cursor is done."""
    results: list = []

    def run_query() -> None:
        results.append(
            client.post(
                "/api/query",
                json={"sql": "SELECT count(*) FROM source.finance_trades", "limit": 5},
            )
        )

    threads = [threading.Thread(target=run_query, daemon=True) for _ in range(6)]
    for t in threads:
        t.start()
    client.post("/api/refresh")
    client.post("/api/refresh")
    for t in threads:
        t.join(timeout=60)

    assert len(results) == 6
    for resp in results:
        assert resp.status_code == 200, resp.text
        assert "No open result set" not in resp.text


def test_saving_a_view_does_not_stall_other_users(client: TestClient) -> None:
    """Saving a view refreshes the catalog, so this is the everyday path."""
    thread, _ = _start_slow_query(client)

    started = time.perf_counter()
    resp = client.post(
        "/api/views",
        json={"schema": "scratch", "name": "quick", "sql": "SELECT 1 AS a"},
    )
    elapsed = time.perf_counter() - started

    assert resp.status_code == 201, resp.text
    assert thread.is_alive(), "slow query ended too early; overlap not proven"
    assert elapsed < 3.0, f"saving a view took {elapsed:.1f}s while a query ran"
    thread.join(timeout=90)


def test_concurrent_queries_all_succeed(client: TestClient) -> None:
    results: list = []
    lock = threading.Lock()

    def run(n: int) -> None:
        r = client.post(
            "/api/query",
            json={"sql": f"SELECT {n} AS n, count(*) FROM source.finance_trades"},
        )
        with lock:
            results.append(r)

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert len(results) == 12
    assert all(r.status_code == 200 for r in results)
