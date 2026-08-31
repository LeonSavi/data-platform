"""Where the platform is allowed to write.

The mirror image of :mod:`dp_core.source`: that module is read-only access to
the share, this one is the writable side. Keeping the two apart is what makes
the read-only rule reviewable - if a module imports ``paths`` it writes, if it
imports ``source`` it does not.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = ["WorkPaths", "work_paths"]


@dataclass(frozen=True)
class WorkPaths:
    """The medallion layout under ``DP_WORK_ROOT``."""

    root: Path

    @property
    def bronze(self) -> Path:
        """Immutable Parquet copies of what was extracted from the share."""
        return self.root / "bronze"

    @property
    def gold(self) -> Path:
        """dbt marts, materialised as external Parquet so the hub can read them
        without fighting dbt for DuckDB's single write lock."""
        return self.root / "gold"

    @property
    def warehouse(self) -> Path:
        """The DuckDB file dbt builds staging and intermediate models in."""
        return self.root / "warehouse.duckdb"

    @property
    def incidents(self) -> Path:
        return self.root / "incidents"

    @property
    def state(self) -> Path:
        """Hub catalog scratch - rebuilt on every scan, safe to wipe."""
        return self.root / "state"

    @property
    def dagster(self) -> Path:
        return self.root / "dagster"

    def ensure(self) -> WorkPaths:
        for p in (self.bronze, self.gold, self.incidents, self.state, self.dagster):
            p.mkdir(parents=True, exist_ok=True)
        return self


def work_paths(root: Path) -> WorkPaths:
    return WorkPaths(Path(root).expanduser().resolve())
