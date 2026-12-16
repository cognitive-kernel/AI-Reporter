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
