from app.analysis.hypothesis_confidence import (
    assess_column_role_hypothesis,
    assess_relationship_hypothesis,
)


def test_relationship_confidence_is_low_without_independent_validation():
    result = assess_relationship_hypothesis({
        "evidence_type": "sampled_value_overlap",
        "shared_distinct_value_count": 8,
        "smaller_sample_coverage": 1.0,
        "larger_sample_coverage": 0.8,
        "from_table": {"data_type": "bigint", "distinct_count": 8, "distinct_ratio": 1.0},
        "to_table": {"data_type": "bigint", "distinct_count": 10, "distinct_ratio": 0.9},
        "verified": False,
    })

    assert result["confidence"] != "high"
    assert result["confidence_assessment"]["validated"] is False
    assert result["confidence_score"] == 0.35
    assert "sampled_value_overlap" in result["confidence_evidence_kinds"]


def test_relationship_orphans_reduce_confidence_and_are_reported():
    base = {
        "evidence_type": "sampled_value_overlap",
        "shared_distinct_value_count": 8,
        "smaller_sample_coverage": 1.0,
        "larger_sample_coverage": 0.8,
        "from_table": {"data_type": "bigint", "distinct_count": 8, "distinct_ratio": 1.0},
        "to_table": {"data_type": "bigint", "distinct_count": 10, "distinct_ratio": 0.9},
        "verified": True,
        "validation_status": "validated_read_only_join",
    }
    clean = assess_relationship_hypothesis({
        **base,
        "validation": {
            "left_sample_distinct_count": 8,
            "right_sample_distinct_count": 10,
            "left_to_right_orphan_count": 0,
            "right_to_left_orphan_count": 0,
        },
    })
    contradicted = assess_relationship_hypothesis({
        **base,
        "validation": {
            "left_sample_distinct_count": 8,
            "right_sample_distinct_count": 10,
            "left_to_right_orphan_count": 2,
            "right_to_left_orphan_count": 0,
        },
    })

    assert clean["confidence_assessment"]["validated"] is False
    assert contradicted["confidence_score"] < clean["confidence_score"]
    assert contradicted["confidence_assessment"]["contradiction_count"] == 1


def test_column_role_confidence_does_not_assign_meaning_from_type_or_label():
    result = assess_column_role_hypothesis({
        "semantic_roles": ["amount"],
        "data_type": "decimal",
        "sample_value_semantics": {"concepts": ["finance"]},
        "sample_non_null_count": 20,
        "sample_distinct_count": 18,
        "sample_distinct_ratio": 0.9,
    }, "amount")

    assert result["role_assessed"] is False
    assert result["confidence"] == "unverified"
    assert result["confidence_assessment"]["validated"] is False
    assert "sample_coverage" in result["evidence_kinds"]
    assert "column_cardinality" in result["evidence_kinds"]
    assert "sampled_type_shape" not in result["evidence_kinds"]
