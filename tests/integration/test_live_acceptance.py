"""Opt-in live acceptance tests for a dedicated read-only SQL Server and local Ollama.

Set AI_REPORTER_SQL_HOST, AI_REPORTER_SQL_DATABASE, AI_REPORTER_SQL_USERNAME,
AI_REPORTER_SQL_PASSWORD, AI_REPORTER_OLLAMA_URL and AI_REPORTER_OLLAMA_MODEL.
Secrets must be supplied through the local environment, never committed.
"""
import os

import pytest

from app.analysis.answer_provenance import build_answer_provenance
from app.analysis.business_concept_validator import validate_business_concept_candidates
from app.analysis.business_concepts import discover_business_concepts
from app.analysis.data_profiler import DataProfiler
from app.ollama import OllamaClient
from app.analysis.multi_source_reconciliation import aggregate_confirmed_source_results
from app.services.assistant import DatabaseAssistant
from app.sqlserver import SqlServerCredentials, connect, inspect_database
from app.sqlserver.query import execute_select


def _required_environment():
    names = (
        "AI_REPORTER_SQL_HOST",
        "AI_REPORTER_SQL_DATABASE",
        "AI_REPORTER_SQL_USERNAME",
        "AI_REPORTER_SQL_PASSWORD",
        "AI_REPORTER_OLLAMA_URL",
        "AI_REPORTER_OLLAMA_MODEL",
    )
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        pytest.skip("Live acceptance environment is not configured: " + ", ".join(missing))


@pytest.fixture(scope="module")
def live_sql():
    _required_environment()
    credentials = SqlServerCredentials(
        host=os.environ["AI_REPORTER_SQL_HOST"],
        port=int(os.getenv("AI_REPORTER_SQL_PORT", "1433")),
        database=os.environ["AI_REPORTER_SQL_DATABASE"],
        username=os.environ["AI_REPORTER_SQL_USERNAME"],
        password=os.environ["AI_REPORTER_SQL_PASSWORD"],
        driver=os.getenv("AI_REPORTER_SQL_DRIVER", "ODBC Driver 18 for SQL Server"),
        encrypt=os.getenv("AI_REPORTER_SQL_ENCRYPT", "true").casefold() == "true",
        trust_server_certificate=(
            os.getenv("AI_REPORTER_SQL_TRUST_CERTIFICATE", "false").casefold() == "true"
        ),
    )
    connection = connect(credentials, timeout=10)
    try:
        snapshot = inspect_database(connection)
        yield connection, snapshot
    finally:
        connection.close()


def test_live_sqlserver_login_is_read_only(live_sql):
    connection, _ = live_sql
    cursor = connection.cursor()
    try:
        cursor.execute(
            "SELECT "
            "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','INSERT') AS can_insert, "
            "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','UPDATE') AS can_update, "
            "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','DELETE') AS can_delete, "
            "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','ALTER') AS can_alter, "
            "IS_SRVROLEMEMBER('sysadmin') AS is_sysadmin, "
            "IS_ROLEMEMBER('db_owner') AS is_db_owner"
        )
        row = cursor.fetchone()
        assert row is not None
        assert all(value in (0, None) for value in row), (
            "The configured SQL login has write or administrator privileges"
        )
    finally:
        cursor.close()


def test_live_catalog_scan_and_independent_object_counts_match(live_sql):
    _, snapshot = live_sql
    unavailable = {
        item.get("area")
        for item in snapshot.get("unavailable", [])
    }
    assert "objects" not in unavailable
    assert "catalog_object_counts" not in unavailable
    reconciliation = snapshot.get("catalog_reconciliation", {})
    assert reconciliation.get("status") == "matched", reconciliation.get("differences")


def test_live_profile_and_business_hypotheses_are_validated_with_aggregates(live_sql):
    connection, snapshot = live_sql
    profiler = DataProfiler(sample_rows=8, max_tables=10)
    profile = profiler.profile(connection, snapshot)
    assert profile["raw_values_disclosed"] is False
    assert profile["indexed_table_count"] <= 10
    if not profile["tables"]:
        pytest.skip("The target database has no visible user tables")

    hypotheses = discover_business_concepts(profile, snapshot)
    if not hypotheses.get("concepts"):
        pytest.skip("No business-concept hypotheses were found in this database")
    result = validate_business_concept_candidates(
        connection, hypotheses, profile, snapshot, timeout=20, max_candidates=10,
    )
    assert result["raw_values_disclosed"] is False
    failed = [item for item in result["results"] if item.get("status") == "query_failed"]
    assert not failed, failed


def test_live_ollama_and_sql_assistant_end_to_end(live_sql, record_property):
    connection, snapshot = live_sql
    client = OllamaClient(
        os.environ["AI_REPORTER_OLLAMA_URL"],
        timeout=int(os.getenv("AI_REPORTER_OLLAMA_TIMEOUT", "120")),
    )
    health = client.health()
    assert health["available"] is True
    model = os.environ["AI_REPORTER_OLLAMA_MODEL"]
    installed = {
        item.get("name") for item in health.get("models", [])
        if isinstance(item, dict)
    }
    assert model in installed, "Configured Ollama model is not installed"

    assistant = DatabaseAssistant(client, model, max_rows=5, timeout=20)
    question = "Return exactly one row with the integer value 1 in a column named health_check."
    result = assistant.answer(connection, question, snapshot)
    assert result.get("sql")
    assert result["data"]["rows"]
    assert result["data"]["rows"][0].get("health_check") == 1
    record_property("question", question)
    record_property("sql", result["sql"])
    record_property("result_rows", repr(result["data"]["rows"]))
    record_property("assistant_answer", result["answer"])




def test_live_ollama_concept_inference_uses_real_profile_evidence(live_sql, record_property):
    connection, snapshot = live_sql
    _required_environment()
    client = OllamaClient(
        os.environ["AI_REPORTER_OLLAMA_URL"],
        timeout=int(os.getenv("AI_REPORTER_OLLAMA_TIMEOUT", "120")),
    )
    model = os.environ["AI_REPORTER_OLLAMA_MODEL"]
    health = client.health()
    assert health["available"] is True
    installed = {
        item.get("name") for item in health.get("models", [])
        if isinstance(item, dict)
    }
    assert model in installed

    profile = DataProfiler(sample_rows=8, max_tables=12).profile(connection, snapshot)
    if not profile["tables"]:
        pytest.skip("The target database has no visible user tables")

    inference = discover_business_concepts(
        profile, snapshot, ollama=client, model=model, max_batches=2,
    )
    assert inference["raw_values_disclosed"] is False
    assert inference["processed_batch_count"] <= 2
    assert inference["successful_batch_count"] == inference["processed_batch_count"], (
        inference.get("errors")
    )
    assert inference["status"] in {"completed", "partial"}

    valid_tables = {
        str(table["table_id"]): {
            f"{table['table_id']}:C{index:04d}"
            for index, column in enumerate(table.get("columns", []), start=1)
            if isinstance(column, dict)
        }
        for table in profile["tables"]
        if isinstance(table, dict) and table.get("table_id")
    }
    for hypothesis in inference.get("hypotheses", []):
        table_id = str(hypothesis.get("table_id") or "")
        assert table_id in valid_tables
        assert set(hypothesis.get("column_ids") or []).issubset(valid_tables[table_id])
        assert hypothesis.get("validated_business_meaning") is False

    validation = {"results": [], "raw_values_disclosed": False}
    if inference.get("hypothesis_count"):
        validation = validate_business_concept_candidates(
            connection, inference, profile, snapshot,
            timeout=20, max_candidates=10,
        )
        assert validation["raw_values_disclosed"] is False
        for item in validation["results"]:
            assert item.get("validated_business_meaning") is False

    record_property("model", model)
    record_property("inference_status", inference["status"])
    record_property("processed_batches", inference["processed_batch_count"])
    record_property("hypothesis_count", inference["hypothesis_count"])
    record_property("validation_result_count", len(validation.get("results", [])))


def test_live_header_detail_hypotheses_are_backed_by_foreign_keys(live_sql):
    connection, snapshot = live_sql
    profile = DataProfiler(sample_rows=8, max_tables=100).profile(connection, snapshot)
    hypotheses = discover_business_concepts(profile, snapshot)
    candidates = hypotheses.get("header_detail_candidates", [])
    if not candidates:
        pytest.skip("No FK-backed header/detail candidates exist in the target database")
    known_fks = {
        item.get("foreign_key_name")
        for item in snapshot.get("catalog", {}).get("foreign_keys", [])
    }
    for candidate in candidates:
        assert candidate.get("foreign_key") in known_fks
        assert candidate.get("header_table_id")
        assert candidate.get("detail_table_id")
        assert candidate.get("validated") is False



def test_live_multi_source_sql_sum_uses_disjoint_read_only_database_scopes(live_sql):
    """Smoke-test a genuine two-database SUM aggregation without business-schema assumptions."""
    names = (
        "AI_REPORTER_SQL2_HOST",
        "AI_REPORTER_SQL2_DATABASE",
        "AI_REPORTER_SQL2_USERNAME",
        "AI_REPORTER_SQL2_PASSWORD",
    )
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        pytest.skip(
            "Second live SQL Server source is not configured: " + ", ".join(missing)
        )

    primary_connection, primary_snapshot = live_sql
    primary_source = {
        "host": os.environ["AI_REPORTER_SQL_HOST"],
        "port": int(os.getenv("AI_REPORTER_SQL_PORT", "1433")),
        "database": os.environ["AI_REPORTER_SQL_DATABASE"],
    }
    secondary_source = {
        "host": os.environ["AI_REPORTER_SQL2_HOST"],
        "port": int(os.getenv("AI_REPORTER_SQL2_PORT", "1433")),
        "database": os.environ["AI_REPORTER_SQL2_DATABASE"],
    }
    if (
        primary_source["host"].casefold() == secondary_source["host"].casefold()
        and primary_source["port"] == secondary_source["port"]
        and primary_source["database"].casefold() == secondary_source["database"].casefold()
    ):
        pytest.skip("The second source must identify a different SQL Server database.")

    secondary_credentials = SqlServerCredentials(
        host=secondary_source["host"],
        port=secondary_source["port"],
        database=secondary_source["database"],
        username=os.environ["AI_REPORTER_SQL2_USERNAME"],
        password=os.environ["AI_REPORTER_SQL2_PASSWORD"],
        driver=os.getenv(
            "AI_REPORTER_SQL2_DRIVER",
            os.getenv("AI_REPORTER_SQL_DRIVER", "ODBC Driver 18 for SQL Server"),
        ),
        encrypt=os.getenv("AI_REPORTER_SQL2_ENCRYPT", "true").casefold() == "true",
        trust_server_certificate=(
            os.getenv("AI_REPORTER_SQL2_TRUST_CERTIFICATE", "false").casefold() == "true"
        ),
    )
    secondary_connection = connect(secondary_credentials, timeout=10)
    try:
        permission_cursor = secondary_connection.cursor()
        try:
            permission_cursor.execute(
                "SELECT "
                "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','INSERT'), "
                "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','UPDATE'), "
                "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','DELETE'), "
                "HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','ALTER'), "
                "IS_SRVROLEMEMBER('sysadmin'), IS_ROLEMEMBER('db_owner')"
            )
            permissions = permission_cursor.fetchone()
            assert permissions is not None
            assert all(value in (0, None) for value in permissions), (
                "The second SQL login has write or administrator privileges"
            )
        finally:
            permission_cursor.close()

        query = (
            "SELECT SUM(CAST(1 AS bigint)) AS [object_total] "
            "FROM sys.objects"
        )
        primary_raw = execute_select(
            primary_connection, query, max_rows=2, timeout=20
        )
        secondary_raw = execute_select(
            secondary_connection, query, max_rows=2, timeout=20
        )
        primary_result_data = {
            key: value for key, value in primary_raw.items() if key != "sql"
        }
        secondary_result_data = {
            key: value for key, value in secondary_raw.items() if key != "sql"
        }
        primary_snapshot = {**primary_snapshot, "source": primary_source}
        secondary_snapshot = {
            "source": secondary_source,
            "catalog": {},
        }

        results = [
            {
                "source_id": "live-primary",
                "display_name": "Primary SQL Server",
                "status": "success",
                "source": primary_source,
                "snapshot_id": 1,
                "result": {
                    "answer": "Read-only system catalog aggregate",
                    "sql": primary_raw["sql"],
                    "data": primary_result_data,
                    "provenance": build_answer_provenance(
                        primary_raw["sql"], primary_snapshot, 1, primary_raw
                    ),
                },
            },
            {
                "source_id": "live-secondary",
                "display_name": "Secondary SQL Server",
                "status": "success",
                "source": secondary_source,
                "snapshot_id": 2,
                "result": {
                    "answer": "Read-only system catalog aggregate",
                    "sql": secondary_raw["sql"],
                    "data": secondary_result_data,
                    "provenance": build_answer_provenance(
                        secondary_raw["sql"], secondary_snapshot, 2, secondary_raw
                    ),
                },
            },
        ]
        contract = {
            "measure_label": "Visible SQL Server object count",
            "disjoint_sources_confirmed": True,
            "disjointness_note": (
                "sys.objects is scoped to each distinct database identity; "
                "the selected source database scopes are different."
            ),
            "source_mappings": [
                {
                    "source_id": source_id,
                    "measure_column": "object_total",
                    "dimension_columns": {},
                    "unit": "object_count",
                    "currency": "not_applicable",
                    "scale": "1",
                    "time_grain": "not_applicable",
                    "measure_grain": "database_object",
                    "confirmation_note": (
                        "The measure is SUM(CAST(1 AS bigint)) over sys.objects."
                    ),
                }
                for source_id in ("live-primary", "live-secondary")
            ],
        }
        combined = aggregate_confirmed_source_results(
            results, ["live-primary", "live-secondary"], contract
        )

        assert combined["status"] == "aggregated", combined.get("reason")
        assert combined["total"] == str(
            int(primary_raw["rows"][0]["object_total"])
            + int(secondary_raw["rows"][0]["object_total"])
        )
        assert len(combined["source_summaries"]) == 2
        assert combined["user_attestations"]["disjoint_sources_confirmed"] is True
    finally:
        secondary_connection.close()
