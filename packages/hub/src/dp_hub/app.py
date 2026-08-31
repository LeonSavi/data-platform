"""The hub's HTTP surface.

FastAPI rather than the stdlib server ParquetHub used, for four reasons that
each turned out to be load-bearing: server-sent events for the AI console,
generated OpenAPI so the frontend's types cannot drift, static mounting for the
built frontend, and sub-path mounting so the whole thing can live inside a
larger app at ``/hub``.

The routes and their payloads are otherwise unchanged, so the existing UI keeps
working against it.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import duckdb
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from dp_core.paths import work_paths
from dp_core.settings import Settings
from dp_hub.assistant import Assistant
from dp_hub.catalog import Catalog, Root
from dp_hub.exports import EXPORT_FORMATS, build_export, suggest_name
from dp_hub.identity import AuthRequired, ScopeRequired, User, resolve_user
from dp_hub.promote import to_dbt_model
from dp_hub.query import run_query
from dp_hub.schemas import (
    AskResponse,
    CatalogResponse,
    DeletedResponse,
    HealthResponse,
    IssuedTokenResponse,
    MeResponse,
    PromoteResponse,
    QueryResponse,
    RevokedResponse,
    TokenListResponse,
    ViewListResponse,
    ViewResponse,
    error_responses,
)
from dp_hub.sqlguard import QueryRejected
from dp_hub.tokens import TokenError, TokenStore
from dp_hub.viewstore import StoredView, ViewStore, ViewStoreError

log = logging.getLogger("dp_hub")

# Declarative only. `resolve_user` reads the header itself, and auto_error=False
# means a missing token still reaches the handler - which matters, because these
# routes also accept a proxy-supplied identity. Its job is to put `bearerAuth`
# into the OpenAPI document, so a generated client knows how to authenticate at
# all. Without it the contract silently omits the only credential the API takes.
bearer = HTTPBearer(
    auto_error=False,
    scheme_name="bearerAuth",
    description=(
        "An API token: `Authorization: Bearer dp_<prefix>_<secret>`. Takes precedence over "
        "the proxy identity header. Behind SSO a browser needs no token."
    ),
)
AUTHENTICATED = [Depends(bearer)]

STATIC_DIR = Path(__file__).parent / "static"
DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parents[4] / "frontend" / "dist"


# --------------------------------------------------------------------------
# request models
# --------------------------------------------------------------------------


class QueryRequest(BaseModel):
    sql: str = Field(default="", description="One read-only statement.")
    limit: int | None = Field(default=None, description="Rows to return; server-capped.")


class ExportRequest(BaseModel):
    sql: str = ""
    format: str = "csv"


class AskRequest(BaseModel):
    question: str = ""
    sql: str = Field(default="", description="What the analyst is currently editing.")


class ViewRequest(BaseModel):
    schema_name: str = Field(alias="schema", description="An allocated workspace schema.")
    name: str = Field(description="Lower-case identifier.")
    sql: str = Field(description="One read-only SELECT. Stored, not executed.")
    description: str = ""

    model_config = {"populate_by_name": True}


class PromoteRequest(BaseModel):
    layer: str = Field(default="marts", description="staging | intermediate | marts")
    materialized: str = "external"


class TokenRequest(BaseModel):
    name: str = Field(default="", description="What this token is for, e.g. 'laptop'.")
    scopes: list[str] = Field(
        default_factory=lambda: ["read"],
        description="'read' by default. Add 'write' to allow saving views.",
    )
    expires_days: int | None = Field(default=90, description="Null for a token that never expires.")


# --------------------------------------------------------------------------
# wiring
# --------------------------------------------------------------------------


# A file download, not JSON. Without this the OpenAPI claims an empty JSON body
# for the endpoint most consumers actually want, and codegen produces nothing
# usable. The headers matter as much as the body: X-Export-Name is how a browser
# learns the filename, and both are CORS-exposed (see the route below).
_EXPORT_200: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "The result set as a file, in the requested format.",
        # Every mime the console can actually ask for, from the one table that
        # defines them - so a new format cannot appear without appearing here.
        "content": {
            mime.split(";")[0]: {"schema": {"type": "string", "format": "binary"}}
            for _ext, mime, _label, _hint in EXPORT_FORMATS.values()
        },
        "headers": {
            "X-Export-Rows": {"description": "Rows written.", "schema": {"type": "integer"}},
            "X-Export-Name": {
                "description": "Suggested filename, derived from the query.",
                "schema": {"type": "string"},
            },
            "Content-Disposition": {
                "description": 'attachment; filename="..."',
                "schema": {"type": "string"},
            },
        },
    }
}


def build_roots(settings: Settings) -> list[Root]:
    """The three medallion tiers, each a schema.

    The source share is listed first because it is what analysts actually
    explore; bronze and gold only exist once the pipeline has run.
    """
    work = work_paths(settings.work_root)
    return [
        Root("source", settings.source_root, "The read-only share. Never written to."),
        Root("bronze", work.bronze, "Immutable extracts landed by the pipeline."),
        Root("gold", work.gold, "dbt marts, materialised as external Parquet."),
    ]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    work = work_paths(settings.work_root).ensure()

    for problem in settings.check():
        log.warning("configuration: %s", problem)

    views = ViewStore(work.root / "views") if settings.views_enabled else None
    tokens = TokenStore(work.root / "tokens") if settings.tokens_enabled else None
    catalog = Catalog(
        build_roots(settings),
        state_dir=work.state,
        include_csv=settings.include_csv,
        max_depth=settings.max_depth,
        # Layer saved views on top of the file-backed tables during each rebuild.
        on_register=(views.register_into if views is not None else None),
    )
    assistant = Assistant(settings.llm_base or None, settings.llm_model, settings.llm_key or None)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        catalog.refresh()
        log.info("catalog ready: %d tables", len(catalog.tables))
        yield
        catalog.close()

    app = FastAPI(
        title="Data Platform Hub",
        version="0.1.0",
        summary="Read-only SQL console over a locked-down file share.",
        root_path=settings.base_path,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.catalog = catalog
    app.state.assistant = assistant
    app.state.views = views
    app.state.tokens = tokens

    # A rejected query is the analyst's normal feedback channel, not a server
    # error - it comes back as 400 with a message they can act on.
    @app.exception_handler(AuthRequired)
    async def _auth_required(request: Request, exc: AuthRequired) -> JSONResponse:
        # WWW-Authenticate is what lets a client tell "your token is bad" apart
        # from "that query was bad" and say `dphub login` instead of guessing.
        return JSONResponse(
            {"error": str(exc)},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer realm="data-platform"'},
        )

    @app.exception_handler(ScopeRequired)
    async def _scope_required(request: Request, exc: ScopeRequired) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=403)

    @app.exception_handler(TokenError)
    async def _token_error(request: Request, exc: TokenError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(ViewStoreError)
    async def _view_rejected(request: Request, exc: ViewStoreError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(QueryRejected)
    async def _rejected(request: Request, exc: QueryRejected) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(duckdb.Error)
    async def _duckdb_error(request: Request, exc: duckdb.Error) -> JSONResponse:
        # DuckDB errors are usually one line. When they are not, the extra lines
        # are a Python traceback from an extension, which helps nobody here - but
        # keep the first two so a message like "Required module 'pytz' failed to
        # import, due to the following Python exception:" does not end on a colon.
        lines = [ln for ln in str(exc).strip().splitlines() if ln.strip()]
        message = lines[0] if len(lines) == 1 else " ".join(lines[:2])
        return JSONResponse({"error": message[:500]}, status_code=400)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        """Never let the frontend receive a plain-text 500 it cannot parse.

        The UI only knows how to read {"error": "..."}; anything else surfaces
        as "the server sent something unreadable", which tells nobody anything.
        """
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"[:500]}, status_code=500)

    _register_api(app)
    _register_views(app)
    _register_tokens(app)
    _register_ui(app)
    return app


# --------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------


def _catalog_payload(app: FastAPI) -> dict[str, Any]:
    settings: Settings = app.state.settings
    catalog: Catalog = app.state.catalog
    assistant: Assistant = app.state.assistant
    payload = catalog.as_json()
    payload["assistant"] = {
        "configured": assistant.configured,
        "model": assistant.model if assistant.configured else "",
    }
    payload["limits"] = {
        "row_limit": settings.row_limit,
        "max_row_limit": settings.max_row_limit,
        "export_limit": settings.export_limit,
        "timeout": settings.query_timeout,
    }
    payload["formats"] = [
        {"id": key, "label": meta[2], "hint": meta[3], "ext": meta[0]}
        for key, meta in EXPORT_FORMATS.items()
    ]
    payload["views"] = {
        "enabled": app.state.views is not None,
        "shared_schemas": settings.shared_schemas,
    }
    payload["tokens"] = {"enabled": app.state.tokens is not None}
    return payload


def _register_api(app: FastAPI) -> None:
    @app.get("/healthz", tags=["ops"], response_model=HealthResponse)
    def healthz() -> dict[str, Any]:
        catalog: Catalog = app.state.catalog
        return {"ok": True, "tables": len(catalog.tables), "errors": len(catalog.errors)}

    @app.get("/api/catalog", tags=["catalog"], response_model=CatalogResponse)
    def get_catalog() -> dict[str, Any]:
        """Schemas, tables, columns, limits and available export formats."""
        return _catalog_payload(app)

    @app.post("/api/refresh", tags=["catalog"], response_model=CatalogResponse)
    def refresh_catalog() -> dict[str, Any]:
        """Rescan every root. Picks up new files without a restart."""
        app.state.catalog.refresh()
        return _catalog_payload(app)

    @app.post(
        "/api/query",
        tags=["query"],
        response_model=QueryResponse,
        responses=error_responses(400, 500),
    )
    def post_query(body: QueryRequest) -> dict[str, Any]:
        """Run one read-only statement and return rows for the grid."""
        settings: Settings = app.state.settings
        limit = body.limit or settings.row_limit
        limit = max(1, min(limit, settings.max_row_limit))
        return run_query(app.state.catalog, body.sql, limit, settings.query_timeout)

    @app.get(
        "/api/export",
        tags=["query"],
        response_class=FileResponse,
        responses={**_EXPORT_200, **error_responses(400, 500)},
    )
    def get_export(sql: str = "", format: str = "csv") -> Response:
        """Same as the POST, in a shape `curl -G` can drive."""
        return _export(app, sql, format)

    @app.post(
        "/api/export",
        tags=["query"],
        response_class=FileResponse,
        responses={**_EXPORT_200, **error_responses(400, 500)},
    )
    def post_export(body: ExportRequest) -> Response:
        """Re-run the query server-side and stream the full result to a file."""
        return _export(app, body.sql, body.format)

    @app.post(
        "/api/ask",
        tags=["assistant"],
        response_model=AskResponse,
        responses=error_responses(400),
    )
    def post_ask(body: AskRequest) -> dict[str, str]:
        """Ask the model for SQL. Schema only is sent; nothing auto-executes."""
        catalog: Catalog = app.state.catalog
        assistant: Assistant = app.state.assistant
        return assistant.ask(body.question, catalog.ddl_summary(), body.sql)


def _export(app: FastAPI, sql: str, fmt: str) -> Response:
    settings: Settings = app.state.settings
    catalog: Catalog = app.state.catalog
    fmt = (fmt or "csv").lower()
    ext, mime = EXPORT_FORMATS.get(fmt, EXPORT_FORMATS["csv"])[:2]

    workdir = Path(tempfile.mkdtemp(prefix="hub-export-", dir=str(catalog.state_dir)))
    try:
        path, rows = build_export(
            catalog,
            sql,
            fmt,
            settings.export_limit,
            # Exports legitimately take longer than an interactive query.
            settings.query_timeout * 4,
            workdir,
        )
        filename = f"{suggest_name(sql)}.{ext}"
        return FileResponse(
            path,
            media_type=mime,
            filename=filename,
            headers={
                "X-Export-Rows": str(rows),
                "X-Export-Name": filename,
                "Access-Control-Expose-Headers": "X-Export-Rows, X-Export-Name",
            },
            # FileResponse streams from disk, so the temp dir has to outlive
            # this function; Starlette runs this once the body is sent.
            background=_cleanup(workdir),
        )
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def _cleanup(workdir: Path):
    from starlette.background import BackgroundTask

    return BackgroundTask(lambda: shutil.rmtree(workdir, ignore_errors=True))


def _register_ui(app: FastAPI) -> None:
    """Serve the built frontend if there is one, else the original console."""
    settings: Settings = app.state.settings
    # The shared client and its generated types. Mounted before the frontend so
    # the catch-all "/" mount below cannot shadow it, and so both the legacy
    # console and any future build consume exactly one copy of api.js.
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    dist = settings.frontend_dist or DEFAULT_FRONTEND_DIST
    if (dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
        return

    legacy = STATIC_DIR / "legacy.html"

    @app.get("/", include_in_schema=False)
    def index() -> HTMLResponse:
        return HTMLResponse(legacy.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# view workspaces
# --------------------------------------------------------------------------
#
# The division gets to save named queries into allocated schemas. It does not
# get to create tables: a view copies no data and creates no new place where
# company data lives, which is the whole point. Note that none of this touches
# /api/query - the console's guard is exactly as tight as it was.


def _require_views(app: FastAPI) -> ViewStore:
    store: ViewStore | None = app.state.views
    if store is None:
        raise ViewStoreError("View workspaces are disabled on this server.")
    return store


def _known_fqns(app: FastAPI) -> set[str]:
    return {t["fqn"] for t in app.state.catalog.tables}


def _register_views(app: FastAPI) -> None:
    @app.get(
        "/api/me",
        tags=["identity"],
        dependencies=AUTHENTICATED,
        response_model=MeResponse,
        responses=error_responses(401),
    )
    def whoami(request: Request) -> dict[str, Any]:
        """Who the proxy says you are, and where you may save views."""
        settings: Settings = app.state.settings
        user = resolve_user(request, settings, app.state.tokens)
        return {
            **user.as_json(),
            "views_enabled": app.state.views is not None,
            "trusting_header": settings.trust_user_header,
        }

    @app.get(
        "/api/views",
        tags=["views"],
        response_model=ViewListResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(401),
    )
    def list_views(request: Request) -> dict[str, Any]:
        store = _require_views(app)
        user = resolve_user(request, app.state.settings, app.state.tokens)
        errors = {e["where"]: e["message"] for e in app.state.catalog.errors}
        out = []
        for view in store.list():
            body = view.as_json()
            body["error"] = errors.get(f"view {view.fqn}")
            body["can_delete"] = user.may_delete(view.owner)
            out.append(body)
        return {"views": out, "writable_schemas": list(user.writable_schemas)}

    @app.get(
        "/api/views/{schema}/{name}",
        tags=["views"],
        response_model=ViewResponse,
        responses=error_responses(400),
    )
    def get_view(schema: str, name: str) -> dict[str, Any]:
        store = _require_views(app)
        view = store.get(schema, name)
        if view is None:
            raise ViewStoreError(f"No view called {schema}.{name}.")
        return view.as_json()

    @app.post(
        "/api/views",
        tags=["views"],
        status_code=201,
        response_model=ViewResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(400, 401, 403),
    )
    def create_view(body: ViewRequest, request: Request) -> dict[str, Any]:
        """Save a view. The SQL is validated, stored, and registered - never materialised."""
        settings: Settings = app.state.settings
        store = _require_views(app)
        user = resolve_user(request, settings, app.state.tokens)
        schema = body.schema_name.strip().lower()

        _require_write(user, "save views")
        if not user.may_write(schema):
            allowed = ", ".join(user.writable_schemas) or "none"
            raise ViewStoreError(
                f"You cannot save into '{schema}'. Your allocated spaces are: {allowed}."
            )
        if schema in {r.schema for r in app.state.catalog.roots}:
            raise ViewStoreError(
                f"'{schema}' is a data root, not a workspace. Save into one of: "
                + ", ".join(user.writable_schemas)
            )

        existing = store.get(schema, body.name.strip().lower())
        if existing is not None and not user.may_delete(existing.owner):
            raise ViewStoreError(
                f"{existing.fqn} belongs to {existing.owner or 'someone else'}. Pick another name."
            )

        # Prove it actually runs before storing it, so a broken view can never
        # be saved and then quietly fail at the next catalog rebuild.
        run_query(app.state.catalog, body.sql, 1, settings.query_timeout)

        stored = store.save(
            StoredView(
                schema=schema,
                name=body.name,
                sql=body.sql,
                owner=user.name,
                description=body.description,
            )
        )
        # Views live inside the catalog database, which is rebuilt wholesale.
        app.state.catalog.refresh()
        return stored.as_json()

    @app.delete(
        "/api/views/{schema}/{name}",
        tags=["views"],
        response_model=DeletedResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(400, 401, 403),
    )
    def delete_view(schema: str, name: str, request: Request) -> dict[str, Any]:
        store = _require_views(app)
        user = resolve_user(request, app.state.settings, app.state.tokens)
        view = store.get(schema, name)
        if view is None:
            raise ViewStoreError(f"No view called {schema}.{name}.")
        _require_write(user, "delete views")
        if not user.may_delete(view.owner):
            raise ViewStoreError(
                f"{view.fqn} belongs to {view.owner or 'someone else'} and only they "
                f"(or an admin) can remove it."
            )
        store.delete(schema, name)
        app.state.catalog.refresh()
        return {"deleted": view.fqn}

    @app.post(
        "/api/views/{schema}/{name}/promote",
        tags=["views"],
        response_model=PromoteResponse,
        responses=error_responses(400),
    )
    def promote_view(schema: str, name: str, body: PromoteRequest | None = None) -> dict[str, Any]:
        """Rewrite a saved view as a dbt model, ready for review.

        Returns the file content rather than writing it: promoting into the
        pipeline is a reviewed change, not something the console does behind the
        backend team's back.
        """
        settings: Settings = app.state.settings
        store = _require_views(app)
        body = body or PromoteRequest()
        view = store.get(schema, name)
        if view is None:
            raise ViewStoreError(f"No view called {schema}.{name}.")

        result = run_query(app.state.catalog, view.sql, 1, settings.query_timeout)
        view_names = {v.fqn: v.name for v in store.list() if v.fqn != view.fqn}

        model = to_dbt_model(
            name=view.name,
            sql=view.sql,
            description=view.description,
            owner=view.owner,
            columns=[{"name": c["name"], "type": c["type"]} for c in result["columns"]],
            catalog_fqns=_known_fqns(app),
            view_names=view_names,
            layer=body.layer,
            materialized=body.materialized,
        )
        return model.as_json()


# --------------------------------------------------------------------------
# api tokens
# --------------------------------------------------------------------------
#
# The console gets its identity from an SSO proxy header. A script cannot
# produce that, so it carries a bearer token instead. A token resolves to its
# owner with their schemas and their ownership rules - and only the scopes it
# was granted, which default to read.


def _require_tokens(app: FastAPI) -> TokenStore:
    store: TokenStore | None = app.state.tokens
    if store is None:
        raise TokenError("API tokens are disabled on this server.")
    return store


def _require_write(user: User, action: str) -> None:
    """Refuse a state-changing call from a read-only credential."""
    if user.may_write_anywhere:
        return
    if user.via == "token":
        raise ScopeRequired(
            f"This API token is read-only, so it cannot {action}. Create a new "
            f"token with the 'write' scope if you need to."
        )
    raise ScopeRequired(f"You do not have permission to {action}.")


def _register_tokens(app: FastAPI) -> None:
    @app.get(
        "/api/tokens",
        tags=["tokens"],
        response_model=TokenListResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(400, 401),
    )
    def list_tokens(request: Request) -> dict[str, Any]:
        """Your own tokens. Admins see everyone's. Secrets are never returned."""
        store = _require_tokens(app)
        user = resolve_user(request, app.state.settings, app.state.tokens)
        owner = None if user.is_admin else user.name
        return {
            "tokens": [t.as_public_json() for t in store.list(owner=owner)],
            "may_issue": user.may_issue_tokens(),
        }

    @app.post(
        "/api/tokens",
        tags=["tokens"],
        status_code=201,
        response_model=IssuedTokenResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(400, 401),
    )
    def create_token(body: TokenRequest, request: Request) -> dict[str, Any]:
        """Mint a token. The secret is in this response and nowhere else.

        Requires an interactive session: **a token cannot mint another token.**
        Without that, a leaked read-only token could issue itself a write-scoped
        one and the read-only default would be decorative.
        """
        store = _require_tokens(app)
        user = resolve_user(request, app.state.settings, app.state.tokens)
        if not user.may_issue_tokens():
            if user.via == "token":
                raise AuthRequired(
                    "A token cannot create another token. Sign in to the console "
                    "and create it there."
                )
            raise AuthRequired(
                "Creating a token needs a signed-in session. This server is not "
                "configured to identify you (DP_TRUST_USER_HEADER is off)."
            )
        issued = store.issue(
            owner=user.name,
            name=body.name,
            scopes=body.scopes,
            expires_days=body.expires_days,
        )
        return issued.as_json()

    @app.delete(
        "/api/tokens/{prefix}",
        tags=["tokens"],
        response_model=RevokedResponse,
        dependencies=AUTHENTICATED,
        responses=error_responses(400, 401),
    )
    def revoke_token(prefix: str, request: Request) -> dict[str, Any]:
        """Revoke a token. The record is kept so the audit trail survives."""
        store = _require_tokens(app)
        user = resolve_user(request, app.state.settings, app.state.tokens)
        record = store.get(prefix)
        if record is None:
            raise TokenError("No such token.")
        if record.owner != user.name and not user.is_admin:
            raise TokenError("That token belongs to someone else.")
        store.revoke(prefix)
        return {"revoked": prefix}
