from app.analysis.data_shape_roles import discover_data_shape_roles


def test_opaque_table_names_and_columns_produce_generic_transaction_shape():
    profile = {
        "tables": [
            {
                "table_id": "T1",
                "schema": "s",
                "table": "X123",
                "sampled_rows": 8,
                "approximate_row_count": 120,
                "columns": [
                    {"column": "A1", "data_type": "datetime2"},
                    {"column": "B7", "data_type": "decimal"},
                    {"column": "C9", "data_type": "nvarchar"},
                ],
            },
            {
                "table_id": "T2",
                "schema": "s",
                "table": "Q9",
                "sampled_rows": 8,
                "columns": [{"column": "Z4", "data_type": "bigint"}],
            },
        ],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T1",
                "to_table_id": "T2",
                "evidence_type": "sampled_value_overlap",
                "verified": False,
                "shared_distinct_value_count": 5,
            }],
            "raw_values_disclosed": False,
        },
    }

    result = discover_data_shape_roles(profile)

    assert result["hypothesis_count"] == 1
    candidate = result["hypotheses"][0]
    assert candidate["table_id"] == "T1"
    assert candidate["role"] == "transactional_record_candidate"
    assert candidate["confidence"] == "low"
    assert candidate["validated"] is False
    assert "concept" not in candidate
    assert result["raw_values_disclosed"] is False


def test_temporal_and_numeric_shape_without_relationship_is_not_classified():
    profile = {
        "tables": [{
            "table_id": "T1",
            "sampled_rows": 8,
            "columns": [
                {"column": "A1", "data_type": "datetime2"},
                {"column": "B7", "data_type": "decimal"},
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    assert discover_data_shape_roles(profile)["hypotheses"] == []


def test_candidate_filter_limits_results_without_losing_relationship_context():
    profile = {
        "tables": [
            {"table_id": "T1", "sampled_rows": 8, "columns": [
                {"column": "A1", "data_type": "date"},
                {"column": "B7", "data_type": "int"},
            ]},
            {"table_id": "T2", "sampled_rows": 8, "columns": [
                {"column": "C1", "data_type": "date"},
                {"column": "D2", "data_type": "int"},
            ]},
        ],
        "data_relationships": {"relationships": [{
            "from_table_id": "T1", "to_table_id": "T2",
            "evidence_type": "sampled_value_overlap",
        }]},
    }

    result = discover_data_shape_roles(profile, candidate_ids={"T2"})

    assert [item["table_id"] for item in result["hypotheses"]] == ["T2"]

def test_data_shape_roles_infer_generic_columns_and_table_shape_without_names():
    profile = {
        "tables": [{
            "table_id": "opaque-1",
            "schema": "s",
            "table": "q17",
            "sampled_rows": 20,
            "approximate_row_count": 900,
            "columns": [
                {"column": "x1", "data_type": "bigint",
                 "sample_non_null_count": 20, "sample_distinct_count": 20,
                 "sample_distinct_ratio": 1.0, "sample_null_ratio": 0.0},
                {"column": "x2", "data_type": "datetime2",
                 "sample_non_null_count": 20, "sample_distinct_count": 18,
                 "sample_distinct_ratio": 0.9, "sample_null_ratio": 0.0},
                {"column": "x3", "data_type": "decimal",
                 "sample_non_null_count": 20, "sample_distinct_count": 16,
                 "sample_distinct_ratio": 0.8, "sample_null_ratio": 0.0,
                 "sample_min": 1, "sample_max": 500, "sample_mean": 72},
                {"column": "x4", "data_type": "int",
                 "sample_non_null_count": 20, "sample_distinct_count": 4,
                 "sample_distinct_ratio": 0.2, "sample_null_ratio": 0.0},
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    result = discover_data_shape_roles(profile)
    shape = result["table_shapes"][0]
    by_column = {item["column"]: {role["role"] for role in item["roles"]}
                 for item in shape["column_role_candidates"]}

    assert "candidate_key_or_identifier" in by_column["x1"]
    assert "temporal_attribute_candidate" in by_column["x2"]
    assert "quantitative_measure_candidate" in by_column["x3"]
    assert "categorical_attribute_candidate" in by_column["x4"]
    assert shape["table_role_candidates"][0]["role"] == "fact_or_event_record_candidate"
    assert shape["validated"] is False
    assert result["validated_count"] == 0


def test_dirty_sample_flags_null_and_constant_columns_without_claiming_invalid_data():
    profile = {
        "tables": [{
            "table_id": "opaque-2",
            "sampled_rows": 10,
            "columns": [
                {"column": "x1", "data_type": "nvarchar",
                 "sample_non_null_count": 6, "sample_distinct_count": 1,
                 "sample_distinct_ratio": 0.1, "sample_null_ratio": 0.4},
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    result = discover_data_shape_roles(profile)
    roles = {role["role"] for item in result["table_shapes"][0]["column_role_candidates"]
             for role in item["roles"]}

    assert "high_null_rate_quality_warning" in roles
    assert "constant_or_near_constant_candidate" in roles
    assert result["table_shapes"][0]["validated"] is False


def test_complete_four_row_table_can_produce_generic_shape_candidates():
    profile = {
        "tables": [{
            "table_id": "T6", "schema": "lab", "table": "opaque",
            "sampled_rows": 4, "approximate_row_count": 4,
            "columns": [
                {"column": "x1", "data_type": "int",
                 "sample_non_null_count": 4, "sample_distinct_count": 4,
                 "sample_distinct_ratio": 1.0, "sample_null_ratio": 0.0},
                {"column": "x2", "data_type": "int",
                 "sample_non_null_count": 4, "sample_distinct_count": 4,
                 "sample_distinct_ratio": 1.0, "sample_null_ratio": 0.0},
                {"column": "x3", "data_type": "datetime2",
                 "sample_non_null_count": 4, "sample_distinct_count": 4,
                 "sample_distinct_ratio": 1.0, "sample_null_ratio": 0.0},
                {"column": "x4", "data_type": "nvarchar",
                 "sample_non_null_count": 4, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.5, "sample_null_ratio": 0.0},
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    shape = discover_data_shape_roles(profile)["table_shapes"][0]
    by_column = {
        item["column"]: {role["role"] for role in item["roles"]}
        for item in shape["column_role_candidates"]
    }

    assert "candidate_key_or_identifier" in by_column["x1"]
    assert "categorical_attribute_candidate" in by_column["x4"]
    assert shape["evidence_scope"] == "sample_matches_catalog_row_estimate"
    assert shape["table_role_candidates"][0]["role"] == "fact_or_event_record_candidate"



def test_validated_relationship_topology_infers_name_independent_table_roles():
    tables = [
        {
            "table_id": "H", "schema": "s", "table": "x1", "sampled_rows": 4,
            "approximate_row_count": 4,
            "columns": [
                {"column": "a", "data_type": "int", "sample_non_null_count": 4,
                 "sample_distinct_count": 4, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "b", "data_type": "int", "sample_non_null_count": 4,
                 "sample_distinct_count": 4, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "c", "data_type": "datetime2", "sample_non_null_count": 4,
                 "sample_distinct_count": 4, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "d", "data_type": "nvarchar", "sample_non_null_count": 4,
                 "sample_distinct_count": 2, "sample_distinct_ratio": 0.5,
                 "sample_null_ratio": 0.0},
            ],
        },
        {
            "table_id": "D", "schema": "s", "table": "x2", "sampled_rows": 6,
            "approximate_row_count": 6,
            "columns": [
                {"column": "a", "data_type": "int", "sample_non_null_count": 6,
                 "sample_distinct_count": 6, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "b", "data_type": "decimal", "sample_non_null_count": 6,
                 "sample_distinct_count": 5, "sample_distinct_ratio": 0.83,
                 "sample_null_ratio": 0.0},
                {"column": "c", "data_type": "int", "sample_non_null_count": 6,
                 "sample_distinct_count": 2, "sample_distinct_ratio": 0.33,
                 "sample_null_ratio": 0.0},
            ],
        },
        {
            "table_id": "S", "schema": "s", "table": "x3", "sampled_rows": 4,
            "approximate_row_count": 4,
            "columns": [
                {"column": "a", "data_type": "int", "sample_non_null_count": 4,
                 "sample_distinct_count": 4, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "b", "data_type": "decimal", "sample_non_null_count": 4,
                 "sample_distinct_count": 2, "sample_distinct_ratio": 0.5,
                 "sample_null_ratio": 0.0},
                {"column": "c", "data_type": "nvarchar", "sample_non_null_count": 4,
                 "sample_distinct_count": 2, "sample_distinct_ratio": 0.5,
                 "sample_null_ratio": 0.0},
            ],
        },
        {
            "table_id": "A", "schema": "s", "table": "x4", "sampled_rows": 5,
            "approximate_row_count": 5,
            "columns": [
                {"column": "a", "data_type": "int", "sample_non_null_count": 5,
                 "sample_distinct_count": 5, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
                {"column": "b", "data_type": "decimal", "sample_non_null_count": 5,
                 "sample_distinct_count": 5, "sample_distinct_ratio": 1.0,
                 "sample_null_ratio": 0.0},
            ],
        },
    ]
    relationships = [
        {"from_table_id": "H", "to_table_id": "D", "verified": True},
        {"from_table_id": "H", "to_table_id": "S",
         "validation_status": "validated_full_scope_read_only_join"},
        {"from_table_id": "H", "to_table_id": "A", "verified": True},
    ]
    result = discover_data_shape_roles({
        "tables": tables,
        "data_relationships": {"relationships": relationships},
    })
    roles = {
        item["table_id"]: {
            role["role"] for role in item["table_role_candidates"]
        }
        for item in result["table_shapes"]
    }
    assert "connected_entity_event_header_candidate" in roles["H"]
    assert "signed_or_categorized_detail_candidate" in roles["D"]
    assert "state_or_status_detail_candidate" in roles["S"]
    assert "numeric_adjustment_detail_candidate" in roles["A"]
    assert result["validated_count"] == 0
