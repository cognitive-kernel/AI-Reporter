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


def test_discovers_opaque_name_relationship_from_key_and_index_metadata():
    profile = {"tables": [
        {"table_id": "T1", "schema": "s", "table": "X123",
         "columns": [{"column": "A1", "data_type": "bigint",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
        {"table_id": "T2", "schema": "s", "table": "Q9",
         "columns": [{"column": "B7", "data_type": "decimal",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
    ]}
    snapshot = {"catalog": {
        "primary_keys": [
            {"schema_name": "s", "table_name": "X123", "constraint_name": "PK_X", "column_name": "A1", "key_ordinal": 1}
        ],
        "unique_constraints": [],
        "indexes": [{
            "schema_name": "s", "table_name": "Q9", "index_name": "IX_Q9_B7",
            "column_name": "B7", "key_ordinal": 1, "is_unique": False, "is_disabled": False,
            "is_hypothetical": False, "has_filter": False,
            "is_included_column": False,
        }],
    }}

    result = discover_unconstrained_relationships(profile, snapshot=snapshot)

    assert len(result["relationships"]) == 1
    relationship = result["relationships"][0]
    assert relationship["evidence_type"] == "probable_metadata_match"
    assert relationship["from_table"]["column"] == "A1"
    assert relationship["to_table"]["column"] == "B7"
    assert relationship["metadata_evidence"]["left_unique_key"] is True
    assert relationship["metadata_evidence"]["right_indexed"] is True
    assert relationship["verified"] is False
    assert relationship["confidence"] == "low"


def test_metadata_relationship_discovery_requires_key_metadata_and_sample_support():
    profile = {"tables": [
        {"table_id": "T1", "schema": "s", "table": "X123",
         "columns": [{"column": "A1", "data_type": "bigint",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
        {"table_id": "T2", "schema": "s", "table": "Q9",
         "columns": [{"column": "B7", "data_type": "decimal",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
    ]}

    no_metadata = discover_unconstrained_relationships(
        profile, snapshot={"catalog": {}}
    )
    assert no_metadata["relationships"] == []

    weak_sample = {
        "tables": [
            {**profile["tables"][0], "columns": [{
                **profile["tables"][0]["columns"][0],
                "sample_distinct_count": 2,
            }]},
            profile["tables"][1],
        ]
    }
    snapshot = {"catalog": {
        "primary_keys": [
            {"schema_name": "s", "table_name": "X123", "column_name": "A1"}
        ],
        "indexes": [{
            "schema_name": "s", "table_name": "Q9", "index_name": "IX_Q9_B7",
            "column_name": "B7", "is_unique": False, "is_disabled": False,
            "is_hypothetical": False, "has_filter": False,
            "is_included_column": False,
        }],
    }}
    assert discover_unconstrained_relationships(
        weak_sample, snapshot=snapshot
    )["relationships"] == []


def test_metadata_relationship_discovery_ignores_disabled_and_filtered_indexes():
    profile = {"tables": [
        {"table_id": "T1", "schema": "s", "table": "X123",
         "columns": [{"column": "A1", "data_type": "bigint",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
        {"table_id": "T2", "schema": "s", "table": "Q9",
         "columns": [{"column": "B7", "data_type": "decimal",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
    ]}
    snapshot = {"catalog": {
        "primary_keys": [
            {"schema_name": "s", "table_name": "X123", "column_name": "A1"}
        ],
        "indexes": [{
            "schema_name": "s", "table_name": "Q9", "index_name": "IX_Q9_B7",
            "column_name": "B7", "is_unique": False, "is_disabled": True,
            "is_hypothetical": False, "has_filter": False,
            "is_included_column": False,
        }],
    }}

    assert discover_unconstrained_relationships(
        profile, snapshot=snapshot
    )["relationships"] == []


def test_composite_primary_key_does_not_make_each_component_unique():
    profile = {"tables": [
        {"table_id": "T1", "schema": "s", "table": "X123",
         "columns": [
             {"column": "A1", "data_type": "bigint",
              "sample_distinct_count": 8, "sample_distinct_ratio": 1.0},
             {"column": "A2", "data_type": "int",
              "sample_distinct_count": 8, "sample_distinct_ratio": 1.0},
         ]},
        {"table_id": "T2", "schema": "s", "table": "Q9",
         "columns": [{"column": "B7", "data_type": "decimal",
                      "sample_distinct_count": 8, "sample_distinct_ratio": 1.0}]},
    ]}
    snapshot = {"catalog": {
        "primary_keys": [
            {"schema_name": "s", "table_name": "X123", "constraint_name": "PK_X",
             "column_name": "A1", "key_ordinal": 1},
            {"schema_name": "s", "table_name": "X123", "constraint_name": "PK_X",
             "column_name": "A2", "key_ordinal": 2},
        ],
        "indexes": [{
            "schema_name": "s", "table_name": "Q9", "index_name": "IX_Q9_B7",
            "column_name": "B7", "key_ordinal": 1, "is_unique": False,
            "is_disabled": False, "is_hypothetical": False, "has_filter": False,
            "is_included_column": False,
        }],
    }}

    result = discover_unconstrained_relationships(profile, snapshot=snapshot)

    assert result["relationships"] == []
