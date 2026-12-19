from app.analysis.semantic_map import build_semantic_map


def test_builds_persistable_semantic_map_without_raw_values():
    profile = {
        "method": "database_wide_profile_v8",
        "table_identity_map": {"T1": {"schema": "s", "table": "x_1"}},
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "x_1",
            "column_count": 2, "profiled_column_count": 2,
            "sampled_rows": 4, "approximate_row_count": 10,
            "relationship_count": 1,
            "columns": [
                {"column": "A1", "data_type": "nvarchar",
                 "semantic_roles": [], "sample_value_semantics": {
                     "concepts": ["sales"], "matched_terms": {"sales": ["فروش"]},
                 }, "sample_value_kinds": {"text": 4},
                 "sample_non_null_count": 4, "sample_null_ratio": 0.0,
                 "sample_distinct_count": 2, "sample_distinct_ratio": 0.5},
            ],
        }],
        "data_relationships": {"relationships": [{
            "from_table_id": "T1", "to_table_id": "T2",
            "evidence_type": "sampled_value_overlap", "verified": True,
            "raw_values": ["secret-sample"],
        }], "raw_values_disclosed": False},
    }

    result = build_semantic_map(profile, {"catalog": {}})

    assert result["method"] == "semantic_map_v5"
    assert result["profile_version"] == "database_wide_profile_v8"
    assert result["tables"][0]["table"] == "x_1"
    assert result["data_relationship_count"] == 1
    assert result["raw_values_disclosed"] is False
    assert "فروش نقدی" not in repr(result)
    assert '"values":' not in repr(result)
    assert "secret-sample" not in repr(result)



def test_semantic_map_includes_name_independent_data_shape_hypotheses():
    profile = {
        "method": "database_wide_profile_v8",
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
    assert result["raw_values_disclosed"] is False


def test_semantic_map_attaches_role_confidence_without_promoting_unvalidated_columns():
    profile = {
        "method": "database_wide_profile_v8",
        "table_identity_map": {"T1": {"schema": "s", "table": "X123"}},
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "X123",
            "sampled_rows": 20,
            "columns": [{
                "column": "A1", "data_type": "decimal",
                "semantic_roles": ["amount"],
                "sample_value_semantics": {"concepts": ["finance"]},
                "sample_non_null_count": 20,
                "sample_distinct_count": 18,
                "sample_distinct_ratio": 0.9,
            }],
        }],
        "data_relationships": {"relationships": []},
    }

    result = build_semantic_map(profile, {"catalog": {}})
    assessment = result["tables"][0]["columns"][0]["semantic_role_confidence"]["amount"]

    assert assessment["confidence"] == "medium"
    assert assessment["confidence_assessment"]["validated"] is False
    assert result["method"] == "semantic_map_v5"


def test_semantic_map_integrates_unverified_document_lifecycle_evidence():
    profile = {
        "method": "database_wide_profile_v11",
        "table_identity_map": {"T1": {"schema": "dbo", "table": "X91"}},
        "tables": [{
            "table_id": "T1",
            "schema": "dbo",
            "table": "X91",
            "columns": [
                {"column": "A1", "semantic_roles": ["document"]},
                {
                    "column": "B7",
                    "semantic_roles": ["status"],
                    "sample_value_semantics": {
                        "concepts": ["status"],
                        "matched_terms": {"status": ["approved", "draft"]},
                        "matched_sample_count": 5,
                    },
                },
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    result = build_semantic_map(profile, {"catalog": {}})

    lifecycle = result["document_lifecycle_evidence"]
    assert lifecycle["candidate_count"] == 1
    assert lifecycle["validated_transition_count"] == 0
    candidate = lifecycle["candidates"][0]
    assert candidate["table"] == "X91"
    assert candidate["observed_status_semantics"][0]["matched_sample_count"] == 5
    assert candidate["validated"] is False



def test_semantic_map_discovers_opaque_lifecycle_state_from_shape_evidence():
    profile = {
        "method": "database_wide_profile_v11",
        "table_identity_map": {"T9": {"schema": "s", "table": "X91"}},
        "tables": [{
            "table_id": "T9",
            "schema": "s",
            "table": "X91",
            "relationship_count": 0,
            "columns": [
                {"column": "A1", "data_type": "bigint", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 8,
                 "sample_distinct_ratio": 1.0},
                {"column": "B7", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "C4", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_non_null_count": 8, "sample_distinct_count": 2,
                 "sample_distinct_ratio": 0.25},
                {"column": "D3", "data_type": "decimal", "semantic_roles": []},
            ],
        }],
        "data_relationships": {
            "relationships": [{
                "from_table_id": "T9",
                "to_table_id": "T10",
                "evidence_type": "sampled_value_overlap",
                "verified": False,
            }]
        },
    }

    result = build_semantic_map(profile, {"catalog": {}})

    lifecycle = result["document_lifecycle_evidence"]
    assert lifecycle["candidate_count"] == 1
    candidate = lifecycle["candidates"][0]
    assert candidate["table_id"] == "T9"
    assert candidate["candidate_role"] == "opaque_process_lifecycle_candidate"
    assert candidate["categorical_state_candidate_columns"] == ["C4"]
    assert candidate["validated"] is False
    assert result["raw_values_disclosed"] is False


def test_semantic_map_reports_lifecycle_candidate_truncation():
    profile = {
        "method": "database_wide_profile_v11",
        "table_identity_map": {},
        "tables": [
            {
                "table_id": f"T{index}",
                "schema": "dbo",
                "table": f"Opaque{index}",
                "relationship_count": 1,
                "columns": [
                    {"column": "A", "data_type": "bigint", "semantic_roles": [],
                     "sample_non_null_count": 8, "sample_distinct_count": 8,
                     "sample_distinct_ratio": 1.0},
                    {"column": "B", "data_type": "datetime2", "semantic_roles": ["date"]},
                    {"column": "C", "data_type": "nvarchar", "semantic_roles": [],
                     "sample_non_null_count": 8, "sample_distinct_count": 2,
                     "sample_distinct_ratio": 0.25},
                ],
            }
            for index in range(110)
        ],
        "data_relationships": {"relationships": []},
    }

    result = build_semantic_map(profile, {"catalog": {}})

    assert result["document_lifecycle_evidence"]["candidate_count"] == 100
    assert result["document_lifecycle_evidence"]["truncated"] is True
    assert result["document_lifecycle_evidence"]["validated_transition_count"] == 0
