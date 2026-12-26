from app.analysis.semantic_map import build_semantic_map


def test_builds_persistable_data_first_semantic_map_without_raw_values():
    profile = {
        "method": "database_wide_profile_v12",
        "table_identity_map": {"T1": {"schema": "s", "table": "X_001"}},
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "X_001",
            "column_count": 2, "profiled_column_count": 2,
            "sampled_rows": 8, "approximate_row_count": 120,
            "relationship_count": 1,
            "columns": [
                {"column": "C_01", "data_type": "nvarchar",
                 "semantic_roles": ["sales"], "sample_value_semantics": {
                     "concepts": [], "matched_terms": {},
                     "value_shape": {"pattern_counts": {"text": 8}},
                 }, "sample_value_kinds": {"text": 8},
                 "sample_non_null_count": 8, "sample_null_ratio": 0.0,
                 "sample_distinct_count": 3, "sample_distinct_ratio": 0.375},
                {"column": "C_02", "data_type": "decimal",
                 "sample_min": 1, "sample_max": 950, "sample_mean": 240},
            ],
        }],
        "data_relationships": {"relationships": [{
            "from_table_id": "T1", "to_table_id": "T2",
            "evidence_type": "sampled_value_overlap", "verified": True,
            "raw_values": ["secret-sample"],
        }], "raw_values_disclosed": False},
    }

    result = build_semantic_map(profile, {"catalog": {}})

    assert result["method"] == "semantic_map_v12_question_conditioned_inference"
    assert result["profile_version"] == "database_wide_profile_v12"
    assert result["tables"][0]["table"] == "X_001"
    assert result["tables"][0]["columns"][0]["semantic_roles"] == []
    assert result["tables"][0]["columns"][1]["sample_max"] == 950
    assert result["data_relationship_count"] == 1
    assert result["raw_values_disclosed"] is False
    assert "secret-sample" not in repr(result)
    assert "sales" not in repr(result)


def test_semantic_map_keeps_opaque_transaction_shape_as_unlabelled_evidence():
    profile = {
        "method": "database_wide_profile_v12",
        "table_identity_map": {
            "T1": {"schema": "s", "table": "X123"},
            "T2": {"schema": "s", "table": "Q9"},
        },
        "tables": [
            {
                "table_id": "T1", "schema": "s", "table": "X123",
                "sampled_rows": 8, "approximate_row_count": 40,
                "relationship_count": 0,
                "columns": [
                    {"column": "A1", "data_type": "datetime2"},
                    {"column": "B7", "data_type": "decimal"},
                ],
            },
            {
                "table_id": "T2", "schema": "s", "table": "Q9",
                "sampled_rows": 8, "approximate_row_count": 20,
                "relationship_count": 0,
                "columns": [{"column": "Z4", "data_type": "bigint"}],
            },
        ],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T1", "to_table_id": "T2",
                "evidence_type": "sampled_value_overlap",
                "verified": False, "shared_distinct_value_count": 5,
            }],
            "raw_values_disclosed": False,
        },
    }

    result = build_semantic_map(profile, {"catalog": {}})

    assert result["data_shape_hypothesis_count"] == 1
    hypothesis = result["data_shape_evidence"]["hypotheses"][0]
    assert hypothesis["table_id"] == "T1"
    assert hypothesis["role"] == "transactional_record_candidate"
    assert hypothesis["validated"] is False
    assert "concept" not in hypothesis
    assert result["business_concept_evidence"]["hypotheses"] == []
    assert result["raw_values_disclosed"] is False


def test_semantic_map_can_defer_global_llm_inference_without_losing_profile_evidence():
    profile = {
        "method": "database_wide_profile_v12",
        "table_identity_map": {"T1": {"schema": "s", "table": "X_001"}},
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "X_001",
            "column_count": 1, "profiled_column_count": 1,
            "sampled_rows": 8, "approximate_row_count": 120,
            "relationship_count": 0,
            "columns": [{
                "column": "C_01", "data_type": "decimal",
                "sample_non_null_count": 8, "sample_null_ratio": 0.0,
                "sample_distinct_count": 4, "sample_distinct_ratio": 0.5,
                "sample_min": 1, "sample_max": 950, "sample_mean": 240,
            }],
        }],
        "data_relationships": {"relationships": [], "raw_values_disclosed": False},
    }

    class MustNotRunOllama:
        def chat(self, *args, **kwargs):
            raise AssertionError("scan-time global LLM inference must be deferred")

    result = build_semantic_map(
        profile, {"catalog": {}},
        ollama=MustNotRunOllama(), model="test-model",
        defer_inference=True,
    )

    evidence = result["business_concept_evidence"]
    assert evidence["status"] == "deferred"
    assert evidence["inference_status"] == "deferred"
    assert evidence["reason"] == "question_conditioned_inference"
    assert evidence["attempted_batch_count"] == 0
    assert evidence["hypotheses"] == []
    assert len(evidence["table_profile_evidence"]) == 1
    assert result["tables"][0]["table_id"] == "T1"
    assert result["data_shape_evidence"]["hypothesis_count"] >= 0
