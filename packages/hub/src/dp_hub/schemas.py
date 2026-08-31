"""Response models — the half of the contract that was missing.

Every handler used to be annotated ``-> dict[str, Any]``, so FastAPI emitted
``{"type": "object", "additionalProperties": true}`` for all sixteen operations.
Requests were typed; responses were an untyped bag. A generated TypeScript
client got ``Record<string, unknown>`` back from every call, which is why
``openapi.json`` was never worth publishing.

These models are deliberately a *description of what the handlers already
return*, not a redesign. Nothing here changes a payload except where noted.

Three things to know before editing:

* **FastAPI filters responses through the model.** A field this file forgets is
  silently dropped from the wire. That is why :class:`CatalogTable` carries
  ``owner`` and ``description`` even though only view-backed rows have them -
  omitting them would have deleted them from every saved view's catalog entry.
* **``schema`` is aliased.** It shadows nothing important, but the field is
  spelled ``schema_name`` in Python and ``schema`` on the wire, matching the
  convention ``ViewRequest`` already set.
* **Errors have two shapes, not one.** See :class:`ErrorResponse` below.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AskResponse",
    "CatalogResponse",
    "DeletedResponse",
    "ErrorResponse",
    "HealthResponse",
    "IssuedTokenResponse",
    "MeResponse",
    "PromoteResponse",
    "QueryResponse",
    "RevokedResponse",
    "TokenListResponse",
    "TokenPublicResponse",
    "ViewListResponse",
    "ViewResponse",
    "error_responses",
]


class ErrorResponse(BaseModel):
    """The domain error envelope: ``{"error": "..."}``.

    Raised through the handlers in ``app.py`` for 400, 401, 403 and 500.

    **This is not the only error shape.** Starlette answers 404, 405 and 422
    itself with ``{"detail": ...}`` - a string for 404/405, a list of validation
    objects for 422 - and never passes through our handlers. Any client has to
    read both; ``dp_hub.static.api.js`` and ``dp_client`` both normalise them.
    """

    error: str


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """``responses=`` entries so error bodies appear in the OpenAPI document.

    Exception handlers are invisible to schema generation, so without this a
    generated client types every failure as ``unknown``.
    """
    known = {
        400: "Rejected - bad SQL, a guard refusal, or an invalid request.",
        401: "No usable credential.",
        403: "Authenticated, but the token lacks the required scope.",
        500: "Unhandled server error.",
    }
    return {code: {"model": ErrorResponse, "description": known[code]} for code in codes}


# --------------------------------------------------------------------------
# health
# --------------------------------------------------------------------------


class HealthResponse(BaseModel):
    ok: bool
    tables: int = Field(description="Tables currently registered in the catalog.")
    errors: int = Field(description="Problems from the last scan.")


# --------------------------------------------------------------------------
# catalog
# --------------------------------------------------------------------------


class ColumnInfo(BaseModel):
    name: str
    type: str = Field(description="The DuckDB type, verbatim.")
    family: Literal["num", "txt", "time", "bool", "other"] = Field(
        description=(
            "Rendering hint, derived from `type`. Sent here as well as on query results so "
            "a client never has to reimplement the mapping."
        )
    )


class RootInfo(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    schema_name: str = Field(alias="schema")
    path: str
    description: str
    present: bool = Field(description="Whether the directory exists right now.")


class CatalogTable(BaseModel):
    """One queryable relation.

    Heterogeneous by construction: file-backed tables come from ``Catalog``,
    view-backed ones from ``ViewStore.register_into``, and both land in the same
    array. ``owner`` and ``description`` are set only on views - but they must
    be declared here, or FastAPI would filter them off the wire.

    File-backed rows consequently gain ``owner: null`` and ``description: null``,
    which they did not carry before. Additive, and the only payload change in
    this file.
    """

    model_config = ConfigDict(populate_by_name=True)

    root: str = Field(description="source | bronze | gold | views")
    schema_name: str = Field(alias="schema")
    table: str
    fqn: str
    kind: Literal["file", "csv", "dataset", "view"]
    path: str
    relpath: str
    bytes: int
    rows: int
    columns: list[ColumnInfo]
    owner: str | None = Field(default=None, description="Views only.")
    description: str | None = Field(default=None, description="Views only.")


class SchemaGroup(BaseModel):
    name: str
    tables: list[CatalogTable]


class CatalogError(BaseModel):
    where: str
    message: str


class AssistantInfo(BaseModel):
    configured: bool = Field(description="False unless both DP_LLM_BASE and DP_LLM_MODEL are set.")
    model: str = Field(description="Empty string when unconfigured.")


class LimitsInfo(BaseModel):
    row_limit: int
    max_row_limit: int
    export_limit: int
    timeout: float


class ExportFormatInfo(BaseModel):
    id: str
    label: str
    hint: str
    ext: str


class ViewsInfo(BaseModel):
    enabled: bool
    shared_schemas: list[str]


class TokensInfo(BaseModel):
    enabled: bool


class CatalogResponse(BaseModel):
    """What the console renders. ``POST /api/refresh`` returns the same shape."""

    roots: list[RootInfo]
    scanned_at: float = Field(description="Epoch seconds; 0.0 before the first scan.")
    table_count: int
    row_count: int
    byte_count: int
    schemas: list[SchemaGroup]
    errors: list[CatalogError]
    assistant: AssistantInfo
    limits: LimitsInfo
    formats: list[ExportFormatInfo]
    views: ViewsInfo
    tokens: TokensInfo


# --------------------------------------------------------------------------
# query
# --------------------------------------------------------------------------


class QueryColumn(BaseModel):
    name: str
    type: str
    family: Literal["num", "txt", "time", "bool", "other"] = Field(
        description="Rendering hint. Clients should use this rather than re-deriving it."
    )


class QueryResponse(BaseModel):
    columns: list[QueryColumn]
    rows: list[list[Any]] = Field(
        description=(
            "Positional cells, aligned to `columns`. Deliberately untyped: any column can "
            "yield null, bool, int, float, str, list or dict once values are made JSON-safe."
        )
    )
    row_count: int
    truncated: bool = Field(
        description=(
            "At least one more row existed. There is no total count - the server fetches "
            "one row beyond the limit and stops."
        )
    )
    elapsed_ms: float


# --------------------------------------------------------------------------
# identity
# --------------------------------------------------------------------------


class MeResponse(BaseModel):
    name: str
    anonymous: bool
    admin: bool
    via: Literal["proxy", "token", "anonymous"]
    scopes: list[str]
    token_prefix: str | None = Field(default=None, description="Set only when via == 'token'.")
    private_schema: str | None = Field(default=None, description="Null for anonymous.")
    shared_schemas: list[str]
    writable_schemas: list[str] = Field(
        description="Where this caller may save. Empty without the 'write' scope."
    )
    allocated_schemas: list[str] = Field(
        description="Workspaces that exist for this user, ignoring scopes. Not the same as "
        "`writable_schemas` - use that one for a 'where can I save?' control."
    )
    may_issue_tokens: bool
    views_enabled: bool
    trusting_header: bool


# --------------------------------------------------------------------------
# views
# --------------------------------------------------------------------------


class ViewResponse(BaseModel):
    """A stored view, as returned by create and get."""

    model_config = ConfigDict(populate_by_name=True)

    schema_name: str = Field(alias="schema")
    name: str
    fqn: str
    sql: str
    owner: str
    description: str
    updated_at: float
    error: str | None = None


class ViewListItem(ViewResponse):
    """The list adds one field the other two shapes do not carry."""

    can_delete: bool


class ViewListResponse(BaseModel):
    views: list[ViewListItem]
    writable_schemas: list[str]


class DeletedResponse(BaseModel):
    deleted: str = Field(description="The fully-qualified name that was removed.")


class PromoteResponse(BaseModel):
    name: str
    path: str = Field(description="Where the model would live in the dbt project.")
    sql: str
    schema_yml: str
    unresolved: list[str] = Field(description="References that matched nothing.")
    sources_used: list[str]
    refs_used: list[str]


# --------------------------------------------------------------------------
# tokens
# --------------------------------------------------------------------------


class TokenPublicResponse(BaseModel):
    prefix: str
    owner: str
    name: str
    scopes: list[str]
    created_at: float
    expires_at: float | None = Field(default=None, description="Null never expires.")
    last_used_at: float | None = None
    revoked: bool
    expired: bool
    active: bool


class IssuedTokenResponse(TokenPublicResponse):
    """Only ``POST /api/tokens`` ever carries the secret, and only once."""

    token: str
    note: str


class TokenListResponse(BaseModel):
    tokens: list[TokenPublicResponse]
    may_issue: bool


class RevokedResponse(BaseModel):
    revoked: str = Field(description="The prefix that was revoked. The record is kept.")


# --------------------------------------------------------------------------
# assistant
# --------------------------------------------------------------------------


class AskResponse(BaseModel):
    sql: str = Field(description="A draft. It still has to clear the guard when run.")
    note: str
