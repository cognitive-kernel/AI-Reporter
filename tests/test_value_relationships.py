from decimal import Decimal

import pytest

from app.analysis.evaluation_metrics import evaluate_relationship_candidates
from app.analysis.value_relationships import (
    canonicalize_sample_value,
    discover_sample_value_relationships,
)


def test_discovers_hidden_relationship_when_column_names_are_unrelated():
    result = discover_sample_value_relationships([
        {"table_id": "T1", "schema": "s", "table": "x_1", "column": "A1",
         "data_type": "bigint", "type_family": "numeric",
         "values": {"101", "102", "103", "104"}, "distinct_ratio": 1.0},
        {"table_id": "T2", "schema": "s", "table": "q_9", "column": "B7",
         "data_type": "decimal", "type_family": "numeric",
         "values": {"101", "102", "103"}, "distinct_ratio": 1.0},
    ])

    assert len(result["relationships"]) == 1
    relationship = result["relationships"][0]
    assert relationship["evidence_type"] == "sampled_value_overlap"
    assert relationship["shared_distinct_value_count"] == 3
    assert relationship["verified"] is False
    assert relationship["from_table"]["column"] == "A1"
    assert relationship["to_table"]["column"] == "B7"
    assert "101" not in repr(result)
    assert result["raw_values_disclosed"] is False


def test_rejects_low_cardinality_and_same_table_overlaps():
    result = discover_sample_value_relationships([
        {"table_id": "T1", "column": "A", "type_family": "numeric",
         "values": {"1", "2"}, "distinct_ratio": 1.0},
        {"table_id": "T1", "column": "B", "type_family": "numeric",
         "values": {"1", "2", "3"}, "distinct_ratio": 0.5},
        {"table_id": "T2", "column": "C", "type_family": "numeric",
         "values": {"1", "2", "3"}, "distinct_ratio": 0.5},
    ])
    assert result["relationships"] == []


def test_normalizes_numeric_values_across_sql_numeric_types():
    assert canonicalize_sample_value(Decimal("10.00"), "numeric") == "1E+1"
    assert canonicalize_sample_value(10, "numeric") == "1E+1"


def test_rejects_incompatible_types():
    result = discover_sample_value_relationships([
        {"table_id": "T1", "column": "A", "type_family": "numeric",
         "values": {"1", "2", "3"}, "distinct_ratio": 1.0},
        {"table_id": "T2", "column": "B", "type_family": "text",
         "values": {"1", "2", "3"}, "distinct_ratio": 1.0},
    ])
    assert result["relationships"] == []



def test_normalizes_sql_server_uniqueidentifier_values():
    from uuid import UUID

    value = UUID("AABBCCDD-1122-3344-5566-77889900AABB")
    assert canonicalize_sample_value(value, "guid") == (
        "aabbccdd11223344556677889900aabb"
    )


def test_opaque_schema_benchmark_measures_false_positive_overlap_candidates():
    shared = {"101", "102", "103", "104", "105", "106"}
    predicted = discover_sample_value_relationships([
        {"table_id": "T1", "column": "A1", "data_type": "bigint",
         "type_family": "numeric", "values": set(shared), "distinct_ratio": 1.0},
        {"table_id": "T2", "column": "B7", "data_type": "bigint",
         "type_family": "numeric", "values": set(shared), "distinct_ratio": 1.0},
        # Same identifiers can occur in an unrelated table; overlap alone
        # cannot establish that this third table participates in the relation.
        {"table_id": "T3", "column": "C9", "data_type": "bigint",
         "type_family": "numeric", "values": set(shared), "distinct_ratio": 1.0},
        {"table_id": "T4", "column": "D4", "data_type": "bigint",
         "type_family": "numeric", "values": {"901", "902", "903", "904"},
         "distinct_ratio": 1.0},
    ])

    expected = [{
        "from_table_id": "T1", "to_table_id": "T2",
        "from_table": {"column": "A1"}, "to_table": {"column": "B7"},
    }]
    metrics = evaluate_relationship_candidates(
        predicted["relationships"], expected,
    )

    assert metrics["true_positive_count"] == 1
    assert metrics["false_positive_count"] == 2
    assert metrics["false_negative_count"] == 0
    assert metrics["precision"] == pytest.approx(1 / 3)
    assert metrics["recall"] == 1.0
    assert all(item["max_shared_value_fanout"] == 3
               for item in predicted["relationships"])
    assert all(item["confidence"] == "low"
               for item in predicted["relationships"])
