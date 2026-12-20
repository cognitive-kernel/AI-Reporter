from datetime import datetime

from app.analysis import document_lifecycle
from app.analysis.document_lifecycle import discover_document_lifecycle


def test_lifecycle_candidate_requires_document_and_status_roles():
    profile = {
        "tables": [
            {
                "table_id": "T1",
                "schema": "sales",
                "table": "SalesDocument",
                "columns": [
                    {"column": "DocumentId", "semantic_roles": ["document"]},
                    {"column": "DocumentStatus", "semantic_roles": ["status"]},
                    {"column": "CreatedDate", "semantic_roles": ["date"]},
                ],
            },
            {
                "table_id": "T2",
                "schema": "sales",
                "table": "Customer",
                "columns": [
                    {"column": "CustomerStatus", "semantic_roles": ["status"]},
                ],
            },
        ],
        "table_identity_map": {},
    }
    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 1
    candidate = result["candidates"][0]
    assert candidate["table"] == "SalesDocument"
    assert candidate["validated"] is False
    assert "read_only_distinct_status_values" in candidate["required_validation"]


def test_lifecycle_reports_fk_neighbors_without_claiming_transitions():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "PurchaseOrder",
            "columns": [
                {"column": "OrderId", "semantic_roles": ["document"]},
                {"column": "Status", "semantic_roles": ["status"]},
            ],
        }],
        "table_identity_map": {},
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo",
        "parent_table": "PurchaseOrder",
        "referenced_schema": "dbo",
        "referenced_table": "Supplier",
        "foreign_key_name": "FK_Order_Supplier",
    }]}}
    result = discover_document_lifecycle(profile, snapshot)

    candidate = result["candidates"][0]
    assert candidate["foreign_key_neighbors"][0]["table"] == "Supplier"
    assert candidate["validated"] is False
    assert result["validated_transition_count"] == 0


def test_empty_or_incomplete_metadata_produces_no_lifecycle_claims():
    assert discover_document_lifecycle({})["candidates"] == []
    result = discover_document_lifecycle({
        "tables": [{
            "schema": "dbo",
            "table": "Something",
            "columns": [{"column": "State", "semantic_roles": ["status"]}],
        }]
    })
    assert result["candidate_count"] == 0


def test_lifecycle_exposes_allowlisted_sampled_status_semantics_as_unverified():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "SalesDocument",
            "columns": [
                {"column": "DocumentId", "semantic_roles": ["document"]},
                {
                    "column": "Status",
                    "semantic_roles": ["status"],
                    "sample_value_semantics": {
                        "concepts": ["status"],
                        "matched_terms": {"status": ["approved", "draft"]},
                        "matched_sample_count": 4,
                    },
                },
            ],
        }],
        "table_identity_map": {},
    }

    candidate = discover_document_lifecycle(profile)["candidates"][0]

    assert candidate["observed_status_semantics"] == [{
        "column": "Status",
        "recognized_concepts": ["status"],
        "matched_terms": {"status": ["approved", "draft"]},
        "matched_sample_count": 4,
        "evidence_scope": "bounded_sample_allowlisted_tokens",
        "validated": False,
    }]
    assert candidate["validated"] is False
    assert "read_only_distinct_status_values" in candidate["required_validation"]



def test_discovers_opaque_state_column_from_low_cardinality_shape_and_relationship():
    profile = {
        "tables": [{
            "table_id": "T009",
            "schema": "s",
            "table": "X91",
            "relationship_count": 0,
            "columns": [
                {
                    "column": "A1",
                    "data_type": "bigint",
                    "semantic_roles": [],
                    "sample_non_null_count": 8,
                    "sample_distinct_count": 8,
                    "sample_distinct_ratio": 1.0,
                },
                {
                    "column": "B7",
                    "data_type": "datetime2",
                    "semantic_roles": ["date"],
                },
                {
                    "column": "C4",
                    "data_type": "nvarchar",
                    "semantic_roles": [],
                    "sample_non_null_count": 8,
                    "sample_distinct_count": 2,
                    "sample_distinct_ratio": 0.25,
                },
                {
                    "column": "D3",
                    "data_type": "decimal",
                    "semantic_roles": [],
                },
            ],
        }],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T009",
                "to_table_id": "T010",
                "evidence_type": "sampled_value_overlap",
                "verified": False,
            }]
        },
    }

    result = discover_document_lifecycle(profile)
    assert result["candidate_count"] == 1
    candidate = result["candidates"][0]
    assert candidate["table"] == "X91"
    assert candidate["candidate_role"] == "opaque_process_lifecycle_candidate"
    assert candidate["status_columns"] == []
    assert candidate["categorical_state_candidate_columns"] == ["C4"]
    assert candidate["validated"] is False
    assert "low_cardinality_categorical_column_shape" in candidate["evidence"]
    assert result["validated_transition_count"] == 0


def test_does_not_promote_high_cardinality_or_sensitive_fields_to_state_candidates():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "Opaque",
            "columns": [
                {"column": "A", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 7,
                 "sample_distinct_ratio": 0.875},
                {"column": "Phone", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
            ],
        }],
        "data_relationships": {
            "relationships": [{"from_table_id": "T1", "to_table_id": "T2"}]
        },
    }

    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 0
    assert result["validated_transition_count"] == 0


def test_lifecycle_candidate_count_is_bounded_and_reports_truncation():
    profile = {
        "tables": [{
            "table_id": f"T{index}",
            "schema": "dbo",
            "table": f"Opaque{index}",
            "columns": [
                {"column": "A", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
            ],
            "relationship_count": 1,
        } for index in range(120)],
    }

    result = discover_document_lifecycle(profile)

    assert result["candidate_count"] == 100
    assert result["truncated"] is True
    assert result["validated_transition_count"] == 0



class _StatusConnection:
    timeout = 0


def _live_status_snapshot():
    profile = {
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "Opaque",
            "columns": [
                {"column": "StateValue", "data_type": "nvarchar"},
                {"column": "EventDate", "data_type": "datetime2"},
            ],
        }]
    }
    snapshot = {
        "catalog": {
            "table_details": [{"schema_name": "dbo", "table_name": "Opaque"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "Opaque",
                 "column_name": "StateValue", "data_type": "nvarchar"},
                {"schema_name": "dbo", "object_name": "Opaque",
                 "column_name": "EventDate", "data_type": "datetime2"},
            ],
        }
    }
    lifecycle_evidence = {
        "candidate_count": 1,
        "truncated": False,
        "candidates": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "Opaque",
            "candidate_role": "opaque_process_lifecycle_candidate",
            "date_columns": ["EventDate"],
            "state_column_candidates": [{
                "column": "StateValue",
                "evidence": "low_cardinality_categorical_shape",
            }],
        }],
    }
    return profile, snapshot, lifecycle_evidence


def test_live_lifecycle_scan_returns_only_grouped_status_frequencies(monkeypatch):
    captured = {}

    def fake_execute_select(connection, sql, max_rows, timeout):
        captured.update(sql=sql, max_rows=max_rows, timeout=timeout)
        return {
            "columns": ["status_value", "row_count", "first_seen", "last_seen"],
            "rows": [{
                "status_value": "Approved",
                "row_count": 12,
                "min_observed_date": datetime(2026, 1, 1),
                "max_observed_date": datetime(2026, 3, 1),
            }],
            "truncated": False,
        }

    monkeypatch.setattr(document_lifecycle, "execute_select", fake_execute_select)
    profile, snapshot, lifecycle_evidence = _live_status_snapshot()

    result = document_lifecycle.collect_live_status_frequencies(
        _StatusConnection(), profile, snapshot, lifecycle_evidence
    )

    assert result["complete"] is True
    assert result["scanned_status_column_count"] == 1
    assert result["status_tables"][0]["status_values"] == [{
        "status_value": "Approved",
        "row_count": 12,
        "min_observed_date": "2026-01-01T00:00:00",
        "max_observed_date": "2026-03-01T00:00:00",
    }]
    assert "GROUP BY" in captured["sql"]
    assert "COUNT_BIG(*)" in captured["sql"]
    assert "SELECT TOP (9)" in captured["sql"]
    assert captured["max_rows"] == 9
    assert result["validated_transition_count"] == 0
    assert result["transition_order_validated"] is False
    assert result["persisted"] is False
    assert result["raw_rows_disclosed"] is False


def test_live_lifecycle_scan_redacts_obvious_personal_identifiers(monkeypatch):
    def fake_execute_select(connection, sql, max_rows, timeout):
        return {
            "columns": ["status_value", "row_count", "first_seen", "last_seen"],
            "rows": [
                {"status_value": "test@example.com", "row_count": 2,
                 "min_observed_date": None, "max_observed_date": None},
                {"status_value": "Pending", "row_count": 8,
                 "first_seen": None, "last_seen": None},
            ],
            "truncated": False,
        }

    monkeypatch.setattr(document_lifecycle, "execute_select", fake_execute_select)
    profile, snapshot, lifecycle_evidence = _live_status_snapshot()

    result = document_lifecycle.collect_live_status_frequencies(
        _StatusConnection(), profile, snapshot, lifecycle_evidence
    )
    status_table = result["status_tables"][0]

    assert status_table["status_values"] == [{
        "status_value": "Pending",
        "row_count": 8,
        "min_observed_date": None,
        "max_observed_date": None,
    }]
    assert status_table["redacted_distinct_value_count"] == 1
    assert "test@example.com" not in repr(result)
    assert result["persisted"] is False


def test_live_lifecycle_scan_reports_partial_coverage_on_query_failure(monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError("query timed out")

    monkeypatch.setattr(document_lifecycle, "execute_select", fail)
    profile, snapshot, lifecycle_evidence = _live_status_snapshot()

    result = document_lifecycle.collect_live_status_frequencies(
        _StatusConnection(), profile, snapshot, lifecycle_evidence
    )

    assert result["complete"] is False
    assert result["failed_status_column_count"] == 1
    assert result["status_tables"] == []
    assert result["transition_order_validated"] is False


def test_live_lifecycle_scan_detects_distinct_value_truncation(monkeypatch):
    def fake_execute_select(connection, sql, max_rows, timeout):
        return {
            "columns": ["status_value", "row_count", "first_seen", "last_seen"],
            "rows": [
                {"status_value": f"State{i}", "row_count": 1,
                 "first_seen": None, "last_seen": None}
                for i in range(9)
            ],
            "truncated": False,
        }

    monkeypatch.setattr(document_lifecycle, "execute_select", fake_execute_select)
    profile, snapshot, lifecycle_evidence = _live_status_snapshot()

    result = document_lifecycle.collect_live_status_frequencies(
        _StatusConnection(), profile, snapshot, lifecycle_evidence
    )

    assert result["complete"] is False
    assert result["status_tables"][0]["distinct_values_truncated"] is True
    assert len(result["status_tables"][0]["status_values"]) == 8



def test_live_lifecycle_scan_does_not_claim_complete_when_no_safe_state_column_exists():
    profile, snapshot, lifecycle_evidence = _live_status_snapshot()
    lifecycle_evidence["candidates"][0]["state_column_candidates"] = [{
        "column": "Phone",
        "evidence": "low_cardinality_categorical_shape",
    }]
    snapshot["catalog"]["columns"][0]["column_name"] = "Phone"
    snapshot["catalog"]["columns"][0]["data_type"] = "nvarchar"
    profile["tables"][0]["columns"][0]["column"] = "Phone"
    profile["tables"][0]["columns"][0]["data_type"] = "nvarchar"

    result = document_lifecycle.collect_live_status_frequencies(
        _StatusConnection(), profile, snapshot, lifecycle_evidence
    )

    assert result["status"] == "no_eligible_status_columns"
    assert result["complete"] is False
    assert result["skipped_sensitive_or_unavailable_column_count"] == 1
    assert result["validated_transition_count"] == 0



def test_live_lifecycle_scan_redacts_unbounded_category_labels():
    assert document_lifecycle._safe_status_label("x" * 49) is None
    assert document_lifecycle._safe_status_label("state_01") == "state_01"



def test_lifecycle_sql_identifier_accepts_ordinary_names_and_rejects_controls():
    assert document_lifecycle._quote_identifier("EventDate") == "[EventDate]"
    assert document_lifecycle._quote_identifier("Odd]Name") == "[Odd]]Name]"
    import pytest
    with pytest.raises(ValueError):
        document_lifecycle._quote_identifier("bad\nname")
