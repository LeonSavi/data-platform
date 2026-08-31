"""The Dagster pipeline: extraction, the folder sensor, and the invariant.

The test that matters most is at the bottom: a full extract run with the whole
share hashed either side of it. Everything else here is detail by comparison.
"""

from __future__ import annotations

import json
from email import message_from_bytes
from pathlib import Path

import duckdb
import pytest
from dagster import build_sensor_context, materialize

from dp_core.settings import Settings
from dp_core.source import SourceFS
from dp_pipelines.extract import EXTRACT_ASSETS, _decode_body
from dp_pipelines.resources import SourceShare, Warehouse
from dp_pipelines.sensors import build_source_sensor
from tests.conftest import assert_source_unchanged


@pytest.fixture
def resources(sample_root: Path, tmp_path: Path) -> dict:
    return {
        "share": SourceShare(root=str(sample_root)),
        "warehouse": Warehouse(work_root=str(tmp_path / "work")),
    }


@pytest.fixture
def bronze(tmp_path: Path) -> Path:
    return tmp_path / "work" / "bronze"


def rows_in(path: Path) -> int:
    con = duckdb.connect()
    try:
        return con.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchone()[0]
    finally:
        con.close()


# -- extraction ------------------------------------------------------------


def test_extract_lands_every_source_as_bronze_parquet(resources: dict, bronze: Path) -> None:
    result = materialize(EXTRACT_ASSETS, resources=resources)
    assert result.success

    produced = {p.stem for p in bronze.glob("*.parquet")}
    assert produced == {
        "trades",
        "positions",
        "instruments",
        "counterparties",
        "emails",
        "documents",
    }
    assert rows_in(bronze / "trades.parquet") == 200
    assert rows_in(bronze / "counterparties.parquet") == 120


def test_hive_partitions_collapse_into_one_table_with_dt_as_a_column(
    resources: dict, bronze: Path
) -> None:
    materialize(EXTRACT_ASSETS, resources=resources)
    con = duckdb.connect()
    try:
        cols = [
            c[0]
            for c in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{bronze / 'trades.parquet'}')"
            ).fetchall()
        ]
        dates = con.execute(
            f"SELECT count(DISTINCT dt) FROM read_parquet('{bronze / 'trades.parquet'}')"
        ).fetchone()[0]
    finally:
        con.close()
    assert "dt" in cols
    assert dates == 3


def test_extraction_is_idempotent(resources: dict, bronze: Path) -> None:
    materialize(EXTRACT_ASSETS, resources=resources)
    first = rows_in(bronze / "trades.parquet")
    materialize(EXTRACT_ASSETS, resources=resources)
    assert rows_in(bronze / "trades.parquet") == first  # not doubled


# -- the corrupt file ------------------------------------------------------


def test_a_corrupt_email_is_quarantined_not_fatal(resources: dict, bronze: Path) -> None:
    """One bad vendor export must not take down the whole mailbox extract."""
    result = materialize(EXTRACT_ASSETS, resources=resources)
    assert result.success

    con = duckdb.connect()
    try:
        statuses = dict(
            con.execute(
                f"SELECT source_path, status FROM read_parquet('{bronze / 'emails.parquet'}')"
            ).fetchall()
        )
    finally:
        con.close()

    bad = [p for p, s in statuses.items() if s != "ok"]
    assert len(bad) == 1 and "corrupt" in bad[0]
    # the row is still there, so counts reconcile
    assert len(statuses) == 4


def test_lenient_base64_does_not_hide_a_corrupt_body(sample_root: Path) -> None:
    """Python's email parser silently drops invalid base64 characters and
    returns a short 'successful' decode - which is why the encoding is
    validated explicitly rather than trusting get_payload(decode=True)."""
    raw = (sample_root / "mailbox" / "2026-08-04-corrupt.eml").read_bytes()
    body, status, error = _decode_body(message_from_bytes(raw))
    assert status == "undecodable"
    assert body == ""
    assert "base64" in error.lower()


def test_good_emails_still_decode(sample_root: Path) -> None:
    raw = (sample_root / "mailbox" / "2026-08-01-daily-nav.eml").read_bytes()
    body, status, error = _decode_body(message_from_bytes(raw))
    assert status == "ok" and error == ""
    assert "NAV per unit" in body


# -- the folder sensor -----------------------------------------------------


def _tick(sensor, cursor: str | None):
    ctx = build_sensor_context(cursor=cursor, sensor_name="source_share_sensor")
    return sensor(ctx)


@pytest.fixture
def sensor(tmp_path: Path):
    share_dir = tmp_path / "share"
    share_dir.mkdir()
    (share_dir / "existing.parquet").write_bytes(b"x" * 100)
    share = SourceShare(root=str(share_dir))
    return build_source_sensor(share, interval=1, job=None), share_dir


def test_a_new_file_needs_two_polls_before_it_is_ingested(sensor) -> None:
    """A file still being copied onto a share is readable and truncated.
    Requiring a stable (size, mtime) across two polls is what stops the
    pipeline reading half a file and reporting success."""
    sense, _share_dir = sensor

    first = _tick(sense, None)
    assert not first.run_requests  # first sighting: skip
    assert "No settled changes" in str(first.skip_reason)

    second = _tick(sense, first.cursor)
    assert second.run_requests  # settled: go


def test_an_unchanged_share_does_not_trigger_runs(sensor) -> None:
    sense, _share_dir = sensor
    cursor = _tick(sense, None).cursor
    settled = _tick(sense, cursor)
    assert settled.run_requests
    third = _tick(sense, settled.cursor)
    assert not third.run_requests  # nothing new, stay quiet


def test_a_file_still_growing_is_not_ingested(sensor) -> None:
    sense, share_dir = sensor
    target = share_dir / "arriving.parquet"

    target.write_bytes(b"a" * 10)
    c1 = _tick(sense, None).cursor
    target.write_bytes(b"a" * 5000)  # still copying
    result = _tick(sense, c1)
    settled = json.loads(result.cursor)["settled"]
    assert "arriving.parquet" not in settled


def test_a_changed_file_settles_and_then_goes_quiet(sensor) -> None:
    """The regression that matters: `settled` must actually advance.

    A file that changes after it was first ingested has to settle again and
    then stop. If the cursor merge lets the carried-over fingerprint win over
    the freshly-settled one, `settled` is pinned to the old version forever,
    the file is reported as changed on *every* subsequent poll, and a full
    extract plus dbt build fires continuously on an idle share.
    """
    sense, share_dir = sensor
    target = share_dir / "existing.parquet"

    settled = _tick(sense, _tick(sense, None).cursor)
    assert settled.run_requests  # initial ingest
    cursor = _tick(sense, settled.cursor).cursor  # quiet

    target.write_bytes(b"y" * 400)  # someone updates the file
    seen = _tick(sense, cursor)
    assert not seen.run_requests  # first sighting of the new version
    resettled = _tick(sense, seen.cursor)
    assert resettled.run_requests  # stable across two polls: ingest it

    # The cursor is the invariant, not the run count: `settled` must now hold
    # the NEW fingerprint. Asserting on size alone is enough and does not
    # depend on mtime resolution.
    recorded = json.loads(resettled.cursor)["settled"]["existing.parquet"]
    assert recorded[0] == 400, (
        f"settled kept the stale fingerprint {recorded} instead of the file's "
        f"current size 400 - the cursor merge order is wrong"
    )

    quiet = _tick(sense, resettled.cursor)
    assert not quiet.run_requests, (
        "the sensor re-triggered on an unchanged share - `settled` never advanced"
    )


def test_the_sensor_survives_an_unreachable_share(tmp_path: Path) -> None:
    share = SourceShare(root=str(tmp_path / "not-mounted"))
    sense = build_source_sensor(share, interval=1, job=None)
    result = _tick(sense, None)
    assert "Could not read the share" in str(result.skip_reason)


# -- the invariant ---------------------------------------------------------


def test_a_full_extract_run_never_writes_to_the_share(resources: dict, sample_root: Path) -> None:
    """Layer 5. Hash every file on the share, run the real pipeline, hash again."""
    fs = SourceFS(sample_root)
    with assert_source_unchanged(fs):
        result = materialize(EXTRACT_ASSETS, resources=resources)
    assert result.success


def test_settings_refuse_a_work_root_inside_the_share(sample_root: Path) -> None:
    """Belt and braces: the pipeline writes a lot, so the destination must not
    be able to end up inside the thing it must never touch."""
    problems = Settings(source_root=sample_root, work_root=sample_root / "work").check()
    assert any("inside DP_SOURCE_ROOT" in p for p in problems)
