"""dbt models as Dagster assets.

The translator is what makes the lineage one connected graph rather than two
disconnected halves: a dbt *source* named ``bronze.trades`` is mapped onto the
Dagster asset ``bronze_trades`` that produced it. Without that, Dagster would
invent a second, unrelated node with the same data and the DAG would lie.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dagster import AssetExecutionContext, AssetKey
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, DbtProject, dbt_assets

from dp_core.paths import work_paths
from dp_core.settings import Settings

__all__ = [
    "build_dbt_assets",
    "dbt_project_for",
    "ensure_manifest",
    "prepare_dbt_env",
    "transform_dir",
]

# .../packages/pipelines/src/dp_pipelines/dbt.py -> .../packages/transform
DEFAULT_TRANSFORM_DIR = Path(__file__).resolve().parents[3] / "transform"


def transform_dir(settings: Settings | None = None) -> Path:
    settings = settings or Settings()
    return Path(settings.dbt_project_dir or DEFAULT_TRANSFORM_DIR)


TRANSFORM_DIR = DEFAULT_TRANSFORM_DIR


def prepare_dbt_env(settings: Settings) -> None:
    """dbt reads paths from the environment, so the same project can point at
    a synthetic tree on a laptop and a real share on the work machine."""
    work = work_paths(settings.work_root).ensure()
    os.environ.setdefault("DP_BRONZE_DIR", str(work.bronze))
    os.environ.setdefault("DP_GOLD_DIR", str(work.gold))
    os.environ.setdefault("DP_WAREHOUSE", str(work.warehouse))
    # dbt writes logs and target/ next to the project; keep them out of the repo.
    os.environ.setdefault("DBT_LOG_PATH", str(work.root / "dbt" / "logs"))
    os.environ.setdefault("DBT_TARGET_PATH", str(work.root / "dbt" / "target"))


class BronzeSourceTranslator(DagsterDbtTranslator):
    """Point dbt's sources at the extract assets that actually produce them."""

    def get_asset_key(self, dbt_resource_props: Mapping[str, Any]) -> AssetKey:
        if dbt_resource_props.get("resource_type") == "source":
            source_name = dbt_resource_props.get("source_name")
            if source_name == "bronze":
                return AssetKey(f"bronze_{dbt_resource_props['name']}")
        return super().get_asset_key(dbt_resource_props)

    def get_group_name(self, dbt_resource_props: Mapping[str, Any]) -> str | None:
        # Group by dbt layer (staging / intermediate / marts) so the UI reads
        # like the folder structure.
        parts = dbt_resource_props.get("fqn") or []
        if len(parts) > 2:
            return parts[1]
        return "dbt"


def dbt_project_for(settings: Settings) -> DbtProject:
    prepare_dbt_env(settings)
    work = work_paths(settings.work_root)
    project_dir = transform_dir(settings)
    return DbtProject(
        project_dir=project_dir,
        profiles_dir=project_dir,
        target_path=Path(work.root) / "dbt" / "target",
    )


def _newest_project_file(project_dir: Path) -> float:
    """mtime of the most recently touched .sql/.yml in the dbt project."""
    return max(
        (
            path.stat().st_mtime
            for pattern in ("**/*.sql", "**/*.yml")
            for path in project_dir.glob(pattern)
            if "target" not in path.parts
        ),
        default=0.0,
    )


def ensure_manifest(project: DbtProject) -> Path:
    """Generate target/manifest.json if it is missing or out of date.

    ``prepare_if_dev()`` only fires under ``dagster dev``, so a fresh checkout
    running anything else - a test, a one-off materialisation, CI - would hit a
    missing manifest. Parsing is cheap and idempotent, so just do it.

    Staleness matters as much as absence. A manifest that predates a new model
    does not fail cleanly: ``dbt build`` runs the model, then dagster-dbt looks
    the event up in the cached manifest and dies on a ``KeyError`` for a node id
    with no obvious connection to what you changed. Re-parse whenever any .sql
    or .yml in the project is newer than the manifest.
    """
    manifest = Path(project.manifest_path)
    project_dir = Path(project.project_dir)
    fresh = manifest.exists() and manifest.stat().st_mtime >= _newest_project_file(project_dir)
    if not fresh:
        DbtCliResource(
            project_dir=os.fspath(project.project_dir),
            profiles_dir=os.fspath(project.profiles_dir),
        ).cli(["parse"], target_path=Path(project.target_path)).wait()
    return manifest


def build_dbt_assets(project: DbtProject):
    """Returns the @dbt_assets-decorated function for *project*."""

    @dbt_assets(manifest=project.manifest_path, dagster_dbt_translator=BronzeSourceTranslator())
    def dp_dbt_assets(context: AssetExecutionContext, dbt: DbtCliResource):
        # `build` runs models and their tests together, so a failing test shows
        # up against the model that broke rather than as a separate mystery run.
        yield from dbt.cli(["build"], context=context).stream()

    return dp_dbt_assets
