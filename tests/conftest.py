from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from dp_core.seed import seed_source
from dp_core.source import SourceFS

# The default `uv sync` deliberately leaves out dagster and dbt - they are ~300 MB
# that only the work machine runs (see the comment in the root pyproject.toml).
# But two test modules import dagster at module scope, so on that install pytest
# died during collection and ran *nothing*: the quickstart in README.md was a
# hard error, and CI never noticed because CI always syncs --group pipelines.
#
# Skip those two rather than fail, so `uv sync && uv run pytest` is a real check
# on a light clone.
collect_ignore = []
try:
    import dagster  # noqa: F401
except ImportError:
    collect_ignore += ["test_agenda.py", "test_pipeline.py"]


@pytest.fixture(scope="session")
def sample_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A seeded sample tree, built once per test session."""
    root = tmp_path_factory.mktemp("sample_source")
    seed_source(root, rows=200)
    return root


@pytest.fixture
def fs(sample_root: Path) -> SourceFS:
    return SourceFS(sample_root)


@contextmanager
def assert_source_unchanged(fs: SourceFS) -> Iterator[None]:
    """Fail if anything under the source root changes inside the block.

    This is layer 5 of the read-only defence. Every test that runs real
    extraction work should wrap it in this, so "we never write to the share"
    is enforced by CI rather than by good intentions.
    """
    before = fs.snapshot()
    yield
    after = fs.snapshot()

    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = sorted(p for p in set(before) & set(after) if before[p] != after[p])

    problems = []
    if added:
        problems.append(f"files created: {added}")
    if removed:
        problems.append(f"files deleted: {removed}")
    if modified:
        problems.append(f"files modified: {modified}")
    if problems:
        raise AssertionError(
            "The source share was written to. It must be treated as read-only.\n  "
            + "\n  ".join(problems)
        )
