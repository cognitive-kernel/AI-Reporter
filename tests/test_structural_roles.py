from app.analysis.structural_roles import discover_structural_roles


def test_structural_candidates_use_fk_topology_not_table_or_column_names():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "s", "table": "X_001"},
            "T2": {"schema": "s", "table": "X_002"},
            "T3": {"schema": "s", "table": "X_003"},
            "T4": {"schema": "s", "table": "X_004"},
        },
        "tables": [
            {"table_id": "T1", "schema": "s", "table": "X_001",
             "columns": [{"column": "C1"}, {"column": "C2"}, {"column": "C3"}]},
            {"table_id": "T2", "schema": "s", "table": "X_002",
             "columns": [{"column": "C1"}, {"column": "C2"}]},
            {"table_id": "T3", "schema": "s", "table": "X_003",
             "columns": [{"column": "C1"}]},
            {"table_id": "T4", "schema": "s", "table": "X_004",
             "columns": [{"column": "C1"}]},
        ],
    }
    snapshot = {"catalog": {"foreign_keys": [
        {"parent_schema": "s", "parent_table": "X_001", "parent_column": "C2",
         "referenced_schema": "s", "referenced_table": "X_003"},
        {"parent_schema": "s", "parent_table": "X_001", "parent_column": "C3",
         "referenced_schema": "s", "referenced_table": "X_004"},
    ]}}

    result = discover_structural_roles(profile, snapshot)
    by_table = {}
    for item in result["hypotheses"]:
        by_table.setdefault(item["table_id"], set()).add(item["role"])

    assert "multi_reference_compact_structure_candidate" in by_table["T1"]
    assert "connected_relational_object_candidate" in by_table["T1"]
    assert result["validated_count"] == 0
    assert all(item["validated"] is False for item in result["hypotheses"])


def test_structural_candidate_filter_limits_results_without_losing_fk_context():
    profile = {
        "table_identity_map": {
            "T1": {"schema": "s", "table": "X_001"},
            "T2": {"schema": "s", "table": "X_002"},
        },
        "tables": [
            {"table_id": "T1", "schema": "s", "table": "X_001",
             "columns": [{"column": "C1"}]},
            {"table_id": "T2", "schema": "s", "table": "X_002",
             "columns": [{"column": "C1"}]},
        ],
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "s", "parent_table": "X_001", "parent_column": "C1",
        "referenced_schema": "s", "referenced_table": "X_002",
    }]}}

    result = discover_structural_roles(profile, snapshot, candidate_ids={"T2"})

    assert result["hypothesis_count"] == 1
    assert result["hypotheses"][0]["table_id"] == "T2"
    assert result["hypotheses"][0]["role"] == "connected_relational_object_candidate"
