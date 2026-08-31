"""Configuration, read from the environment and nowhere else.

Every path, host and credential the platform uses arrives through here, which
is what lets one repo serve both a personal laptop pointed at a synthetic
sample tree and a work laptop pointed at a mapped V: drive.
"""

from __future__ import annotations

from functools import cached_property
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dp_core.source import SourceFS

__all__ = ["Settings", "settings"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # -- roots --------------------------------------------------------------
    source_root: Path = Field(default=Path("./data/sample_source"))
    work_root: Path = Field(default=Path("./data/work"))
    require_ro_mount: bool = False

    # -- hub ----------------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8080
    base_path: str = ""
    row_limit: int = 1000
    max_row_limit: int = 50_000
    export_limit: int = 1_000_000
    query_timeout: float = 30.0
    include_csv: bool = True
    max_depth: int = 4
    # Where the built frontend lives. Defaults to ../frontend/dist relative to
    # the source tree, which is only correct for an editable install.
    frontend_dist: Path | None = None

    # -- identity -----------------------------------------------------------
    # Authentication is delegated to a reverse proxy doing SSO, which passes the
    # authenticated username on a header. The hub never handles credentials.
    #
    # SECURITY: trust_user_header must stay false unless a proxy in front of
    # this process *strips* the header from inbound client requests. Without
    # that, anyone can set it and impersonate anyone.
    user_header: str = "X-Forwarded-User"
    trust_user_header: bool = False
    anonymous_user: str = "anonymous"

    # -- api tokens ---------------------------------------------------------
    # Bearer tokens let a script authenticate without a browser. They resolve
    # to their owner with read scope only, unless write is granted at
    # creation. See dp_hub.tokens.
    tokens_enabled: bool = True

    # -- view workspaces ----------------------------------------------------
    views_enabled: bool = True
    # Comma-separated. Shared spaces the backend team allocates; anyone may
    # write here. Every user additionally gets a private "user_<name>" schema.
    shared_view_schemas: str = "scratch"
    # Comma-separated usernames allowed to delete other people's views.
    admin_users: str = ""

    # -- assistant ----------------------------------------------------------
    llm_base: str = ""
    llm_model: str = ""
    llm_key: str = ""

    # -- hermes -------------------------------------------------------------
    hermes_url: str = "http://127.0.0.1:9119"
    hermes_enabled: bool = False

    # -- dbt ----------------------------------------------------------------
    # Defaults to packages/transform relative to the source tree, which is
    # only correct for an editable install.
    dbt_project_dir: Path | None = None

    # -- operational agenda ---------------------------------------------------
    # The workbook holding the corporate-action pipeline and the task calendar,
    # relative to DP_SOURCE_ROOT. Read positionally, so dp_pipelines.agenda
    # refuses to run if its header stops matching.
    agenda_relpath: str = "operations/agenda.xlsx"

    # The header the first sheet must have, comma-separated, in order. Every
    # sheet after the first is headerless and read by position, so this is the
    # contract the whole parse depends on.
    #
    # It lives here, and not as a constant in the code, because a real
    # workbook's column names ARE the schema this repo is forbidden to publish
    # (rule 2 in AGENTS.md). The default below describes the *synthetic*
    # workbook `dp_core.seed` generates. On the work machine the real header
    # goes in .env, which is gitignored, and never into a tracked file.
    #
    # The bronze column names are NOT taken from here - they are fixed and
    # generic in dp_pipelines.agenda.FIELDS - so pointing this at a real
    # workbook changes what is validated, never what is published.
    agenda_columns: str = (
        "Date,Effective-From,Scope,Category,Company,ISIN,Event Type,Details,"
        "Products,Task,Comments,Ref A,Ref B,On-Hold?,Stage 1,Stage 2,Stage 3"
    )

    # -- dagster ------------------------------------------------------------
    dagster_graphql: str = "http://127.0.0.1:3000/graphql"
    sensor_interval: int = 60

    @field_validator("source_root", "work_root")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        return Path(v).expanduser().resolve()

    @field_validator("base_path")
    @classmethod
    def _normalise_base(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if v and not v.startswith("/"):
            v = "/" + v
        return v

    # -- derived ------------------------------------------------------------

    @property
    def shared_schemas(self) -> list[str]:
        """Shared workspace schemas, in declaration order, de-duplicated."""
        seen: list[str] = []
        for raw in self.shared_view_schemas.split(","):
            name = raw.strip().lower()
            if name and name not in seen:
                seen.append(name)
        return seen

    @property
    def agenda_header(self) -> list[str]:
        """The expected first-sheet header, in order."""
        return [name.strip() for name in self.agenda_columns.split(",") if name.strip()]

    @property
    def admins(self) -> set[str]:
        return {a.strip() for a in self.admin_users.split(",") if a.strip()}

    @property
    def assistant_configured(self) -> bool:
        return bool(self.llm_base and self.llm_model)

    @cached_property
    def source(self) -> SourceFS:
        """The one sanctioned handle on the source share."""
        return SourceFS(self.source_root, require_readonly=self.require_ro_mount)

    def check(self) -> list[str]:
        """Problems worth telling the operator about at startup."""
        problems: list[str] = []
        if not self.source_root.exists():
            problems.append(f"DP_SOURCE_ROOT does not exist: {self.source_root}")
        if self.work_root == self.source_root:
            problems.append("DP_WORK_ROOT must not be the same as DP_SOURCE_ROOT.")
        elif self.source_root in self.work_root.parents:
            problems.append(
                f"DP_WORK_ROOT ({self.work_root}) is inside DP_SOURCE_ROOT "
                f"({self.source_root}). The platform would write into the share it "
                f"must never touch."
            )
        return problems


settings = Settings()
