from app.services.discovery_evidence import attach_relationship_evidence


def test_sampled_value_relationships_reach_the_main_relationship_graph():
    profile = {
        "tables": [
            {"table_id": "T1", "schema": "s", "table": "x_1", "columns": []},
            {"table_id": "T2", "schema": "s", "table": "q_9", "columns": []},
        ],
        "table_identity_map": {
            "T1": {"schema": "s", "table": "x_1"},
            "T2": {"schema": "s", "table": "q_9"},
        },
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T1",
                "to_table_id": "T2",
                "from_table": {
                    "schema": "s", "table": "x_1",
                    "column": "A1", "data_type": "bigint",
                },
                "to_table": {
                    "schema": "s", "table": "q_9",
                    "column": "B7", "data_type": "decimal",
                },
                "evidence_type": "sampled_value_overlap",
                "shared_distinct_value_count": 5,
                "confidence": "medium",
                "verified": False,
            }],
            "raw_values_disclosed": False,
        },
    }
    analysis = {"tables": [{"table_id": "T1"}, {"table_id": "T2"}]}

    result = attach_relationship_evidence(analysis, profile, {"catalog": {}})

    graph_edges = result["relationship_evidence"]["direct_relationships"]
    assert len(graph_edges) == 1
    assert graph_edges[0]["evidence_type"] == "probable_sample_value_overlap"
    assert graph_edges[0]["from_table_id"] == "T1"
    assert graph_edges[0]["to_table_id"] == "T2"
    assert graph_edges[0]["verified"] is False
    assert result["sampled_value_relationship_evidence"]["raw_values_disclosed"] is False


def test_opaque_metadata_relationships_reach_discovery_evidence():
    profile = {
        "tables": [
            {"table_id": "T1", "schema": "s", "table": "X123",
             "columns": [{"column": "A1", "data_type": "bigint",
                          "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
            {"table_id": "T2", "schema": "s", "table": "Q9",
             "columns": [{"column": "B7", "data_type": "decimal",
                          "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
        ],
        "table_identity_map": {
            "T1": {"schema": "s", "table": "X123"},
            "T2": {"schema": "s", "table": "Q9"},
        },
    }
    snapshot = {"catalog": {
        "primary_keys": [
            {"schema_name": "s", "table_name": "X123", "constraint_name": "PK_X", "column_name": "A1", "key_ordinal": 1}
        ],
        "indexes": [{
            "schema_name": "s", "table_name": "Q9", "index_name": "IX_Q9_B7",
            "column_name": "B7", "key_ordinal": 1, "is_unique": False, "is_disabled": False,
            "is_hypothetical": False, "has_filter": False,
            "is_included_column": False,
        }],
    }}

    result = attach_relationship_evidence(
        {"tables": [{"table_id": "T1"}, {"table_id": "T2"}]},
        profile, snapshot,
    )

    candidates = result["unconstrained_relationship_evidence"]["relationships"]
    assert len(candidates) == 1
    assert candidates[0]["evidence_type"] == "probable_metadata_match"
    assert candidates[0]["verified"] is False
