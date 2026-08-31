"""The hub: catalog, guard, query and exports, against the sample share."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dp_core.settings import Settings
from dp_core.source import SourceFS
from dp_hub.app import create_app
from dp_hub.sqlguard import QueryRejected, check_query, strip_literals, type_family
from tests.conftest import assert_source_unchanged


@pytest.fixture(scope="module")
def client(sample_root: Path, tmp_path_factory: pytest.TempPathFactory):
    settings = Settings(
        source_root=sample_root,
        work_root=tmp_path_factory.mktemp("work"),
        include_csv=True,
        row_limit=100,
        max_row_limit=5000,
    )
    with TestClient(create_app(settings)) as c:
        yield c


# -- the guard -------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "DESCRIBE SELECT 1",
        "SHOW TABLES",
        "SUMMARIZE SELECT 1",
        "SELECT 'drop table users' AS harmless",
        "SELECT 1 -- insert into x",
        "SELECT 1 /* delete from y */",
    ],
)
def test_guard_allows_reads(sql: str) -> None:
    assert check_query(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "COPY (SELECT 1) TO 'out.parquet'",
        "ATTACH 'other.duckdb'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "PRAGMA database_list",
        "SET memory_limit='1GB'",
        "CREATE TABLE t AS SELECT 1",
        "INSERT INTO t VALUES (1)",
        "DELETE FROM t",
        "DROP TABLE t",
        "UPDATE t SET a = 1",
        "SELECT 1; DROP TABLE t",
        "EXPORT DATABASE 'dump'",
        "",
        "   ",
    ],
)
def test_guard_rejects_writes(sql: str) -> None:
    with pytest.raises(QueryRejected):
        check_query(sql)


def test_literals_are_blanked_before_keyword_matching() -> None:
    """The whole reason SELECT 'drop table' is allowed and `; DROP` is not."""
    assert "drop" not in strip_literals("SELECT 'drop table'").lower()
    assert "drop" in strip_literals("SELECT 1; DROP TABLE x").lower()


@pytest.mark.parametrize(
    ("duck_type", "family"),
    [
        ("BIGINT", "num"),
        ("DECIMAL(18,4)", "num"),
        ("DOUBLE", "num"),
        ("VARCHAR", "txt"),
        ("UUID", "txt"),
        ("DATE", "time"),
        ("TIMESTAMP", "time"),
        ("INTERVAL", "time"),
        ("BOOLEAN", "bool"),
        ("STRUCT(a INT)", "other"),
        ("INTEGER[]", "other"),
        ("BLOB", "other"),
    ],
)
def test_type_families(duck_type: str, family: str) -> None:
    assert type_family(duck_type) == family


# -- catalog ---------------------------------------------------------------


def test_catalog_exposes_the_three_tiers(client: TestClient) -> None:
    cat = client.get("/api/catalog").json()
    assert [r["name"] for r in cat["roots"]] == ["source", "bronze", "gold"]
    # bronze and gold are empty until the pipeline has run; source is not
    assert next(r for r in cat["roots"] if r["name"] == "source")["present"]


def test_catalog_flattens_folders_into_table_names(client: TestClient) -> None:
    cat = client.get("/api/catalog").json()
    fqns = {t["fqn"] for s in cat["schemas"] for t in s["tables"]}
    assert "source.finance_positions" in fqns
    assert "source.finance_trades" in fqns  # hive dataset, read as one table
    assert "source.reference_instruments" in fqns
    assert "source.reference_counterparties" in fqns  # the loose CSV


def test_hive_partition_column_is_present(client: TestClient) -> None:
    cat = client.get("/api/catalog").json()
    trades = next(
        t for s in cat["schemas"] for t in s["tables"] if t["fqn"] == "source.finance_trades"
    )
    assert "dt" in {c["name"] for c in trades["columns"]}
    assert trades["kind"] == "dataset"
    assert trades["rows"] == 200


def test_catalog_reports_no_scan_errors(client: TestClient) -> None:
    assert client.get("/api/catalog").json()["errors"] == []


def test_healthz(client: TestClient) -> None:
    body = client.get("/healthz").json()
    assert body["ok"] and body["tables"] > 0


# -- query -----------------------------------------------------------------


def test_query_returns_typed_columns(client: TestClient) -> None:
    body = client.post(
        "/api/query", json={"sql": "SELECT * FROM source.finance_positions LIMIT 5"}
    ).json()
    assert body["row_count"] == 5
    families = {c["name"]: c["family"] for c in body["columns"]}
    assert families["isin"] == "txt"
    assert families["units"] == "num"
    assert families["as_of"] == "time"


def test_query_flags_truncation(client: TestClient) -> None:
    body = client.post(
        "/api/query", json={"sql": "SELECT * FROM source.finance_trades", "limit": 10}
    ).json()
    assert body["row_count"] == 10
    assert body["truncated"] is True


def test_query_limit_is_capped_server_side(client: TestClient) -> None:
    body = client.post(
        "/api/query", json={"sql": "SELECT * FROM source.finance_trades", "limit": 999_999}
    ).json()
    assert body["row_count"] <= 5000


def test_rejected_query_is_a_400_with_a_readable_message(client: TestClient) -> None:
    resp = client.post("/api/query", json={"sql": "COPY (SELECT 1) TO 'x.parquet'"})
    assert resp.status_code == 400
    assert "reads data" in resp.json()["error"]


def test_broken_sql_is_a_400_not_a_500(client: TestClient) -> None:
    resp = client.post("/api/query", json={"sql": "SELECT * FROM nope.missing"})
    assert resp.status_code == 400
    assert "error" in resp.json()


def test_nulls_survive_the_round_trip(client: TestClient) -> None:
    body = client.post(
        "/api/query",
        json={
            "sql": "SELECT market_value FROM source.finance_positions "
            "WHERE market_value IS NULL LIMIT 3"
        },
    ).json()
    assert body["rows"] and all(row[0] is None for row in body["rows"])


# -- exports ---------------------------------------------------------------

SQL = "SELECT isin, units, market_value FROM source.finance_positions LIMIT 25"


@pytest.mark.parametrize("fmt", ["csv", "tsv", "json", "ndjson", "md", "parquet", "xlsx"])
def test_every_export_format_produces_a_file(client: TestClient, fmt: str) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": fmt})
    assert resp.status_code == 200, resp.text
    assert int(resp.headers["x-export-rows"]) == 25
    assert resp.headers["x-export-name"].endswith(f".{fmt}")
    assert len(resp.content) > 0


def test_csv_has_a_bom_so_excel_gets_the_encoding_right(client: TestClient) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": "csv"})
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert resp.content.decode("utf-8-sig").splitlines()[0] == "isin,units,market_value"


def test_xlsx_is_a_real_workbook(client: TestClient, tmp_path: Path) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": "xlsx"})
    out = tmp_path / "export.xlsx"
    out.write_bytes(resp.content)
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"} <= names
        sheet = zf.read("xl/worksheets/sheet1.xml").decode()
    assert 'state="frozen"' in sheet  # header row stays put
    assert "<autoFilter" in sheet  # filters on
    assert sheet.count("<row ") == 26  # header + 25 rows


def test_markdown_right_aligns_numeric_columns(client: TestClient) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": "md"})
    assert resp.text.splitlines()[1] == "| --- | ---: | ---: |"


def test_export_over_get_for_curl(client: TestClient) -> None:
    resp = client.get("/api/export", params={"sql": SQL, "format": "csv"})
    assert resp.status_code == 200
    assert int(resp.headers["x-export-rows"]) == 25


def test_export_filename_is_named_after_the_table(client: TestClient) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": "csv"})
    assert resp.headers["x-export-name"].startswith("source_finance_positions-")


def test_unknown_export_format_is_rejected(client: TestClient) -> None:
    resp = client.post("/api/export", json={"sql": SQL, "format": "xls"})
    assert resp.status_code == 400
    assert "not a format" in resp.json()["error"]


def test_export_refuses_a_write_statement(client: TestClient) -> None:
    resp = client.post(
        "/api/export", json={"sql": "COPY (SELECT 1) TO '/tmp/x.csv'", "format": "csv"}
    )
    assert resp.status_code == 400


# -- assistant -------------------------------------------------------------


def test_assistant_is_off_and_says_so(client: TestClient) -> None:
    assert client.get("/api/catalog").json()["assistant"]["configured"] is False
    resp = client.post("/api/ask", json={"question": "how many trades?"})
    assert resp.status_code == 400
    assert "DP_LLM_BASE" in resp.json()["error"]


# -- ui --------------------------------------------------------------------


def test_index_serves_the_console(client: TestClient) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "<!doctype html>" in resp.text.lower()


def test_openapi_schema_is_generated(client: TestClient) -> None:
    """This is what the frontend's TypeScript types are generated from."""
    schema = client.get("/openapi.json").json()
    assert set(schema["paths"]) >= {
        "/api/catalog",
        "/api/query",
        "/api/export",
        "/api/refresh",
        "/api/ask",
        "/healthz",
    }


# -- the point of all of it ------------------------------------------------


def test_serving_the_whole_api_never_writes_to_the_share(
    client: TestClient, sample_root: Path
) -> None:
    """Catalog, query and every export format, with the share hashed either side."""
    fs = SourceFS(sample_root)
    with assert_source_unchanged(fs):
        client.post("/api/refresh")
        client.get("/api/catalog")
        client.post("/api/query", json={"sql": "SELECT * FROM source.finance_trades LIMIT 50"})
        client.post("/api/query", json={"sql": "SELECT * FROM source.reference_counterparties"})
        for fmt in EXPORT_FORMATS_TO_CHECK:
            client.post("/api/export", json={"sql": SQL, "format": fmt})


EXPORT_FORMATS_TO_CHECK = ["csv", "tsv", "json", "ndjson", "md", "parquet", "xlsx"]


# -- regressions found by the demo-readiness probe -------------------------


def test_timestamptz_values_work(client: TestClient) -> None:
    """duckdb imports pytz lazily to build tz-aware datetimes. It reached the
    default install only transitively via dagster/dbt, so a plain `uv sync`
    pruned it and `SELECT now()` died with a truncated, meaningless error."""
    resp = client.post("/api/query", json={"sql": "SELECT now() AS t, current_timestamp AS c"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["rows"][0][0]


def test_at_time_zone_works(client: TestClient) -> None:
    resp = client.post(
        "/api/query",
        json={
            "sql": "SELECT executed_at AT TIME ZONE 'UTC' AS t FROM source.finance_trades LIMIT 1"
        },
    )
    assert resp.status_code == 200, resp.text


def test_a_deeply_nested_value_is_an_error_object_not_a_plain_500(
    client: TestClient,
) -> None:
    """jsonable() recurses per nesting level. An uncapped RecursionError escaped
    as a plain-text 500 that the frontend cannot parse."""
    sql = "SELECT " + "[" * 400 + "1" + "]" * 400 + " AS x"
    resp = client.post("/api/query", json={"sql": sql})
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert "error" in body or "rows" in body
    if "rows" in body:
        assert "nested deeper than" in str(body["rows"])


def test_explain_can_be_downloaded(client: TestClient) -> None:
    """EXPLAIN is the one allowed statement DuckDB will not treat as a
    subquery, so the export wrapper produced a parser error that blamed the
    analyst's SQL for a fault in ours."""
    grid = client.post("/api/query", json={"sql": "EXPLAIN SELECT * FROM source.finance_trades"})
    assert grid.status_code == 200

    export = client.post(
        "/api/export",
        json={"sql": "EXPLAIN SELECT * FROM source.finance_trades", "format": "csv"},
    )
    assert export.status_code == 200, export.text
    assert int(export.headers["x-export-rows"]) >= 1


@pytest.mark.parametrize("fmt", ["csv", "tsv", "json", "ndjson", "md", "xlsx"])
def test_wrappable_statements_still_export(client: TestClient, fmt: str) -> None:
    resp = client.post(
        "/api/export",
        json={"sql": "DESCRIBE SELECT * FROM source.finance_trades", "format": fmt},
    )
    assert resp.status_code == 200, resp.text


def test_nan_and_infinity_are_blank_in_markdown_not_the_word_none(
    client: TestClient,
) -> None:
    """The md branch tested the raw value for None before jsonable() had mapped
    NaN to None, so it wrote the Python repr into the table."""
    resp = client.post(
        "/api/export",
        json={"sql": "SELECT 'nan'::DOUBLE AS n, 'inf'::DOUBLE AS i, 1.5 AS ok", "format": "md"},
    )
    assert resp.status_code == 200
    assert "None" not in resp.text
    assert resp.text.splitlines()[2] == "|  |  | 1.5 |"


def test_carriage_returns_do_not_split_a_markdown_row(client: TestClient) -> None:
    resp = client.post(
        "/api/export",
        json={"sql": "SELECT 'left' || chr(13) || 'right' AS v, 1 AS n", "format": "md"},
    )
    assert resp.status_code == 200
    assert "\r" not in resp.text
    assert "| left right | 1 |" in resp.text


def test_pipes_are_still_escaped_in_markdown(client: TestClient) -> None:
    resp = client.post(
        "/api/export",
        json={"sql": "SELECT 'a|b' AS v", "format": "md"},
    )
    assert "a\\|b" in resp.text
