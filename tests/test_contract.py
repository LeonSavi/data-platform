"""The API contract: it must be complete, and it must be committed.

The hub's OpenAPI document used to describe every response as an untyped bag,
because each handler was annotated ``-> dict[str, Any]``. That made the
generated document worthless to any consumer and made ``docs/`` claims about
"generated types" false. These tests stop it regressing.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dp_hub.app import create_app

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = ROOT / "packages" / "hub" / "openapi.json"
TYPES = ROOT / "packages" / "hub" / "src" / "dp_hub" / "static" / "api.d.ts"


@pytest.fixture(scope="module")
def spec() -> dict:
    return create_app().openapi()


def _json_schemas(spec: dict):
    """(operation, status, schema) for every JSON response the API declares."""
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            for status, response in operation.get("responses", {}).items():
                media = response.get("content", {}).get("application/json")
                if media is not None:
                    yield f"{method.upper()} {path}", status, media.get("schema", {})


def test_no_response_is_an_untyped_object(spec: dict) -> None:
    """The regression that matters.

    ``{"type": "object", "additionalProperties": true}`` is what FastAPI emits
    for a handler with no ``response_model``. A generated client turns that into
    ``Record<string, unknown>``, which is not a contract.
    """
    untyped = [
        f"{op} -> {status}"
        for op, status, schema in _json_schemas(spec)
        if schema == {} or schema.get("additionalProperties") is True
    ]
    assert not untyped, "these responses are untyped; add a response_model:\n  " + "\n  ".join(
        untyped
    )


def test_every_operation_declares_a_success_response(spec: dict) -> None:
    missing = []
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            responses = operation.get("responses", {})
            if not ({"200", "201"} & set(responses)):
                missing.append(f"{method.upper()} {path}")
    assert not missing, f"no success response declared: {missing}"


def test_error_bodies_are_in_the_document(spec: dict) -> None:
    """Exception handlers are invisible to schema generation.

    Without explicit ``responses=``, a generated client types every failure as
    ``unknown`` - so the one thing a caller most needs to handle is the one
    thing the contract omits.
    """
    query = spec["paths"]["/api/query"]["post"]["responses"]
    assert "400" in query, "the guard's refusal is not in the contract"
    ref = query["400"]["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("ErrorResponse")


def test_the_export_routes_declare_a_file_not_json(spec: dict) -> None:
    """They stream a file. Saying 'object' there would be a lie."""
    for method in ("get", "post"):
        content = spec["paths"]["/api/export"][method]["responses"]["200"]["content"]
        assert (
            "application/json" not in content
            or content["application/json"]["schema"].get("format") == "binary"
        )
        assert any(m["schema"].get("format") == "binary" for m in content.values())


def test_catalog_columns_carry_the_render_hint(spec: dict) -> None:
    """The console used to reimplement type_family in JavaScript because the
    catalog did not send it. One rule, one place."""
    props = spec["components"]["schemas"]["ColumnInfo"]["properties"]
    assert "family" in props


def test_the_committed_contract_is_current() -> None:
    """``scripts/gen-contract.py --check`` is what CI runs; run it here too, so
    a forgotten regeneration fails locally rather than in the pipeline."""
    assert OPENAPI.is_file(), "packages/hub/openapi.json is not committed"
    assert TYPES.is_file(), "api.d.ts is not committed"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen-contract.py"), "--check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_the_committed_document_matches_the_app(spec: dict) -> None:
    committed = json.loads(OPENAPI.read_text(encoding="utf-8"))
    assert committed == spec


def test_the_shared_client_is_shipped_with_the_hub() -> None:
    """It has to be served, or the console cannot import it."""
    static = ROOT / "packages" / "hub" / "src" / "dp_hub" / "static"
    assert (static / "api.js").is_file()
    console = (static / "legacy.html").read_text(encoding="utf-8")
    assert 'type="module"' in console
    assert "./static/api.js" in console, "the console is not using the shared client"
    assert "async function api(" not in console, "the console still has its own fetch wrapper"
