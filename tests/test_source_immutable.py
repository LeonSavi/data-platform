"""Layer 5: proof, not promise.

``assert_source_unchanged`` is the harness every pipeline test will wrap real
extraction work in from Phase 3 onward. These tests prove the harness itself
works - that it passes on read-only work and fails loudly on a write - so that
a green pipeline test actually means something.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from dp_core.source import SourceFS
from tests.conftest import assert_source_unchanged


def test_reading_everything_changes_nothing(fs: SourceFS) -> None:
    with assert_source_unchanged(fs):
        for stat in fs.walk(max_depth=32):
            fs.read_bytes(stat.relpath)
            fs.stat(stat.relpath)
        fs.fingerprint()


def test_duckdb_reading_the_share_changes_nothing(fs: SourceFS) -> None:
    """DuckDB is the component most likely to write - it loves temp files."""
    import duckdb

    with assert_source_unchanged(fs):
        con = duckdb.connect()
        try:
            con.execute(
                f"SELECT count(*) FROM read_parquet('{fs.root}/finance/trades/**/*.parquet', "
                f"hive_partitioning=true)"
            ).fetchall()
            con.execute(f"SELECT * FROM '{fs.root}/finance/positions.parquet' LIMIT 10").fetchall()
            con.execute(
                f"SELECT * FROM read_csv('{fs.root}/reference/counterparties.csv')"
            ).fetchall()
        finally:
            con.close()


@pytest.mark.parametrize("violation", ["modify", "create", "delete"])
def test_the_detector_actually_catches_writes(tmp_path: Path, violation: str) -> None:
    root = tmp_path / "share"
    root.mkdir()
    (root / "kept.txt").write_text("original")
    fs = SourceFS(root)

    with (
        pytest.raises(AssertionError, match="must be treated as read-only"),
        assert_source_unchanged(fs),
    ):
        if violation == "modify":
            (root / "kept.txt").write_text("tampered")
        elif violation == "create":
            (root / "new.txt").write_text("intruder")
        else:
            (root / "kept.txt").unlink()
