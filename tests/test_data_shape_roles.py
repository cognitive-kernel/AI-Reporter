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
    assert "sales" not in repr(candidate)
    assert "purchase" not in repr(candidate)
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
