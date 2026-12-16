from app.analysis.unconstrained_relationships import discover_unconstrained_relationships


def test_discovers_exact_column_name_matches_with_compatible_types_as_unverified():
    profile = {"tables": [
        {"table_id": "T1", "schema": "dbo", "table": "Invoice",
         "columns": [{"column": "CustomerID", "data_type": "int"}]},
        {"table_id": "T2", "schema": "dbo", "table": "Customer",
         "columns": [{"column": "CustomerID", "data_type": "bigint"}]},
    ]}

    result = discover_unconstrained_relationships(profile)
    assert result["truncated"] is False
    assert len(result["relationships"]) == 1
    relationship = result["relationships"][0]
    assert relationship["evidence_type"] == "probable_column_name_and_type_match"
    assert relationship["verified"] is False
    assert relationship["confidence"] == "low"
    assert relationship["from_table"]["column"] == "CustomerID"
    assert relationship["to_table"]["column"] == "CustomerID"


def test_does_not_infer_relationship_from_generic_id_or_incompatible_types():
    profile = {"tables": [
        {"table_id": "T1", "schema": "dbo", "table": "A",
         "columns": [{"column": "ID", "data_type": "int"},
                     {"column": "Code", "data_type": "int"}]},
        {"table_id": "T2", "schema": "dbo", "table": "B",
         "columns": [{"column": "ID", "data_type": "int"},
                     {"column": "Code", "data_type": "nvarchar"}]},
    ]}

    result = discover_unconstrained_relationships(profile)
    assert result["relationships"] == []


def test_limits_results_and_respects_candidate_scope():
    profile = {"tables": [
        {"table_id": f"T{i}", "schema": "dbo", "table": f"Table{i}",
         "columns": [{"column": "SharedKey", "data_type": "int"}]}
        for i in range(4)
    ]}

    result = discover_unconstrained_relationships(profile, {"T1", "T2", "T3"}, max_pairs=2)
    assert len(result["relationships"]) == 2
    assert result["truncated"] is True
    assert all(
        item["from_table_id"] != "T0" and item["to_table_id"] != "T0"
        for item in result["relationships"]
    )
