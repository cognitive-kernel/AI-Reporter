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



def test_open_vocabulary_hypotheses_preserve_unrecognized_concept_and_valid_opaque_refs():
    from app.analysis.business_concepts import attach_open_vocabulary_hypotheses

    profile = {
        "tables": [{
            "table_id": "T00007",
            "columns": [
                {"column": "a_17", "data_type": "decimal"},
                {"column": "b_03", "data_type": "datetime2"},
            ],
        }]
    }
    model_analysis = {
        "role": "an unfamiliar domain concept",
        "operation": "aggregate",
        "tables": [{
            "table_id": "T00007",
            "reason": "Observed distribution and relationship evidence",
            "confidence": "medium",
        }],
        "measures": [{"column_id": "T00007:C0001"}],
        "dimensions": [{"column_id": "T00007:C9999"}],
        "formula_components": [],
        "evidence_requirements": ["reconcile with independent records"],
        "ambiguities": ["alternative interpretation remains possible"],
    }

    result = attach_open_vocabulary_hypotheses(model_analysis, profile)

    assert result["hypothesis_count"] == 1
    hypothesis = result["hypotheses"][0]
    assert hypothesis["concept"] == "an unfamiliar domain concept"
    assert hypothesis["table_id"] == "T00007"
    assert hypothesis["referenced_column_ids"] == ["T00007:C0001"]
    assert hypothesis["validated"] is False
    assert result["validated_concept_count"] == 0


def test_open_vocabulary_hypothesis_builder_rejects_unknown_objects_and_unknown_role():
    from app.analysis.business_concepts import attach_open_vocabulary_hypotheses

    profile = {"tables": [{"table_id": "T1", "columns": [{"column": "C1"}]}]}
    unknown_object = attach_open_vocabulary_hypotheses({
        "role": "new concept",
        "tables": [{"table_id": "T404"}],
    }, profile)
    unknown_role = attach_open_vocabulary_hypotheses({
        "role": "unknown",
        "tables": [{"table_id": "T1"}],
    }, profile)

    assert unknown_object["hypotheses"] == []
    assert unknown_role["hypotheses"] == []



def test_open_vocabulary_hypothesis_keeps_only_bounded_generic_checks_on_referenced_columns():
    from app.analysis.business_concepts import attach_open_vocabulary_hypotheses

    profile = {"tables": [{
        "table_id": "T7",
        "columns": [
            {"column": "a", "data_type": "decimal"},
            {"column": "b", "data_type": "int"},
        ],
    }]}
    analysis = {
        "role": "unfamiliar concept",
        "tables": [{"table_id": "T7"}],
        "measures": [{"column_id": "T7:C0001"}],
        "validation_plan": {"checks": [
            {"column_id": "T7:C0001", "metric": "mean",
             "operator": "gte", "value": 10},
            {"column_id": "T7:C0002", "metric": "min",
             "operator": "gte", "value": 1},
            {"column_id": "T7:C0001", "metric": "role_sales",
             "operator": "gte", "value": 1},
            {"column_id": "T7:C0001", "metric": "mean",
             "operator": "gte", "value": float("inf")},
            {"column_id": "T7:C0001", "metric": "mean",
             "operator": "gte", "value": 10 ** 10000},
        ]},
    }

    result = attach_open_vocabulary_hypotheses(analysis, profile)
    hypothesis = result["hypotheses"][0]

    assert hypothesis["referenced_column_ids"] == ["T7:C0001", "T7:C0002"]
    assert hypothesis["validation_plan"]["checks"] == [
        {
            "column_id": "T7:C0001",
            "metric": "mean",
            "operator": "gte",
            "value": 10.0,
        },
        {
            "column_id": "T7:C0002",
            "metric": "min",
            "operator": "gte",
            "value": 1.0,
        },
    ]
    assert hypothesis["validated_business_meaning"] is False
    candidate = result["concepts"]["unfamiliar concept"][0]
    assert candidate["column_ids"] == ["T7:C0001", "T7:C0002"]
    assert candidate["validation_plan"]["checks"] == hypothesis["validation_plan"]["checks"]
