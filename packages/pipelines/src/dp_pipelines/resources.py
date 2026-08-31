"""Dagster resources.

The important one is :class:`SourceShare`. Assets never touch the share
directly - they ask this resource, which hands back a :class:`SourceFS`, which
has no write method. That is what makes "the pipeline cannot write to V:"
something you can check by reading imports rather than by reading every asset.
"""

from pathlib import Path

from dagster import ConfigurableResource
from pydantic import PrivateAttr

from dp_core.paths import WorkPaths, work_paths
from dp_core.settings import Settings
from dp_core.source import SourceFS

__all__ = ["SourceShare", "Warehouse", "build_resources"]


class SourceShare(ConfigurableResource):
    """Read-only access to the source share."""

    root: str
    require_readonly: bool = False

    _fs: SourceFS | None = PrivateAttr(default=None)

    @property
    def fs(self) -> SourceFS:
        if self._fs is None:
            self._fs = SourceFS(self.root, require_readonly=self.require_readonly)
        return self._fs

    def resolve(self, relpath: str) -> Path:
        """A validated absolute path, for handing to DuckDB.

        DuckDB reads Parquet far faster than Python can, so tabular extracts let
        it read the file itself - but the path still goes through SourceFS
        first, so containment is checked exactly once and in one place.
        """
        return self.fs.resolve(relpath)


class Warehouse(ConfigurableResource):
    """Where the pipeline is allowed to write."""

    work_root: str

    @property
    def paths(self) -> WorkPaths:
        return work_paths(Path(self.work_root)).ensure()

    def bronze_path(self, name: str) -> Path:
        return self.paths.bronze / f"{name}.parquet"


def build_resources(settings: Settings | None = None) -> dict[str, object]:
    settings = settings or Settings()
    return {
        "share": SourceShare(
            root=str(settings.source_root),
            require_readonly=settings.require_ro_mount,
        ),
        "warehouse": Warehouse(work_root=str(settings.work_root)),
    }
