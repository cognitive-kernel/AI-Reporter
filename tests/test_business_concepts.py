from app.analysis.business_concepts import discover_business_concepts


def test_business_concept_discovery_does_not_assign_roles_from_names_or_labels():
    profile = {
        "tables": [{
            "table_id": "T1", "table": "SalesLedger", "semantic_tokens": ["sales"],
            "sampled_rows": 8, "columns": [
                {"column": "Amount", "data_type": "decimal", "semantic_roles": ["amount"]},
            ],
        }],
        "table_identity_map": {"T1": {"schema": "dbo", "table": "SalesLedger"}},
    }

    result = discover_business_concepts(profile)

    assert result["concepts"] == {}
    assert result["hypotheses"] == []
    assert result["hypothesis_count"] == 0
    assert result["table_profile_evidence"][0]["table_id"] == "T1"
    assert result["table_profile_evidence"][0]["column_profiles"][0]["data_type"] == "decimal"


def test_opaque_database_profile_is_exposed_as_evidence_not_business_truth():
    profile = {
        "tables": [{
            "table_id": "T9", "schema": "s", "table": "X_001",
            "sampled_rows": 8, "approximate_row_count": 120,
            "columns": [
                {"column": "C_01", "data_type": "datetime2",
                 "sample_min": "2026-01-01", "sample_max": "2026-01-08"},
                {"column": "C_02", "data_type": "decimal",
                 "sample_min": 1, "sample_max": 950, "sample_mean": 240},
                {"column": "C_03", "data_type": "nvarchar",
                 "sample_value_semantics": {"concepts": [], "value_shape": {
                     "pattern_counts": {"text": 8}, "distinct_ratio": 0.25,
                 }}},
            ],
        }],
        "table_identity_map": {"T9": {"schema": "s", "table": "X_001"}},
        "data_relationships": {"relationships": []},
    }

    result = discover_business_concepts(profile, candidate_ids={"T9"})

    assert result["concepts"] == {}
    assert result["hypotheses"] == []
    evidence = result["table_profile_evidence"][0]
    assert evidence["table_id"] == "T9"
    assert evidence["column_profiles"][1]["sample_max"] == 950
    assert result["raw_values_disclosed"] is False


def test_candidate_filter_limits_profile_evidence_without_inventing_concepts():
    profile = {
        "tables": [
            {"table_id": "T1", "table": "X1", "columns": []},
            {"table_id": "T2", "table": "X2", "columns": []},
        ],
        "table_identity_map": {},
    }

    result = discover_business_concepts(profile, candidate_ids={"T2"})

    assert [item["table_id"] for item in result["table_profile_evidence"]] == ["T2"]
