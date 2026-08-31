"""What Dagster loads.

    DAGSTER_HOME=$PWD/data/work/dagster \\
        uv run dagster dev -m dp_pipelines.definitions
"""

from dagster import AssetSelection, Definitions, define_asset_job
from dagster_dbt import DbtCliResource

from dp_core.settings import Settings
from dp_pipelines.agenda import AGENDA_ASSETS, AGENDA_CHECKS
from dp_pipelines.dbt import (
    build_dbt_assets,
    dbt_project_for,
    ensure_manifest,
    transform_dir,
)
from dp_pipelines.extract import EXTRACT_ASSETS
from dp_pipelines.resources import build_resources
from dp_pipelines.sensors import build_source_sensor


def build_definitions(settings: Settings | None = None) -> Definitions:
    settings = settings or Settings()
    resources = build_resources(settings)

    project_dir = transform_dir(settings)
    project = dbt_project_for(settings)
    # A fresh checkout has no manifest; parse once so `dagster dev`, tests and
    # one-off materialisations all work without a separate `dbt parse` step.
    ensure_manifest(project)
    project.prepare_if_dev()

    dbt_asset_defs = build_dbt_assets(project)
    all_assets = [*EXTRACT_ASSETS, *AGENDA_ASSETS, dbt_asset_defs]

    # Extract everything, then build every dbt model and run its tests.
    ingest_job = define_asset_job(
        name="ingest_and_transform",
        selection=AssetSelection.all(),
        description="Land the share into bronze, then build and test every dbt model.",
    )

    return Definitions(
        assets=all_assets,
        asset_checks=AGENDA_CHECKS,
        jobs=[ingest_job],
        sensors=[
            build_source_sensor(resources["share"], settings.sensor_interval, ingest_job),
        ],
        resources={
            **resources,
            "dbt": DbtCliResource(project_dir=project_dir, profiles_dir=str(project_dir)),
        },
    )


defs = build_definitions()
