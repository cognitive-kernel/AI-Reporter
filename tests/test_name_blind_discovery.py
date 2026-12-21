import json

from app.services.assistant import DatabaseAssistant


def test_discovery_projection_excludes_all_object_names_and_preserves_data_evidence():
    projected = DatabaseAssistant._name_blind_discovery_projection(
        candidates=[{
            "table_id": "T00001",
            "schema": "secret_schema",
            "table": "x9",
            "approximate_row_count": 120,
            "columns": [{
                "column": "c_001",
                "data_type": "decimal",
                "sample_distinct_count": 18,
                "sample_distinct_ratio": 0.9,
                "sample_value_kinds": {"numeric": 20},
            }],
        }],
        relationship_graph=[{
            "from_table_id": "T00001",
            "to_table_id": "T00002",
            "from_table": {"schema": "secret_schema", "table": "x9", "column": "c_001"},
            "to_table": {"schema": "other_schema", "table": "z7", "column": "q_8"},
            "evidence_type": "validated_read_only_join",
            "verified": True,
        }],
        indirect_paths=[{
            "table_ids": ["T00001", "T00002"],
            "hop_count": 2,
            "steps": [{"from_column": {"column": "c_001"}}],
        }],
        sampled_relationships=[],
    )

    serialized = json.dumps(projected, ensure_ascii=False)

    for forbidden in ("secret_schema", "other_schema", "x9", "z7", "c_001", "q_8"):
        assert forbidden not in serialized

    assert projected["candidates"][0]["table_id"] == "T00001"
    assert projected["candidates"][0]["columns"][0]["column_id"] == "T00001:C0001"
    assert projected["candidates"][0]["columns"][0]["data_type"] == "decimal"
    assert projected["candidates"][0]["columns"][0]["sample_distinct_count"] == 18
    assert projected["relationship_graph"][0]["from_column_id"] == "T00001:C0001"
    assert projected["relationship_graph"][0]["verified"] is True
    assert projected["indirect_relationship_paths"][0]["table_ids"] == [
        "T00001", "T00002"
    ]


def test_discovery_projection_does_not_emit_predefined_semantic_roles():
    projected = DatabaseAssistant._name_blind_discovery_projection(
        candidates=[{
            "table_id": "T00003",
            "columns": [{
                "column": "field_a",
                "data_type": "nvarchar",
                "semantic_roles": ["sales", "amount"],
                "sample_value_kinds": {"text": 4},
            }],
        }],
        relationship_graph=[],
        indirect_paths=[],
        sampled_relationships=[],
    )

    column = projected["candidates"][0]["columns"][0]
    assert "semantic_roles" not in column
    assert column["column_id"] == "T00003:C0001"
