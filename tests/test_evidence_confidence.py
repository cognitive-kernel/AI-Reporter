from app.analysis.evidence_confidence import assess_evidence_confidence


def test_confidence_uses_independent_evidence_families_and_sample_coverage():
    evidence = [
        {"kind": "object_name_tokens"},
        {"kind": "semantic_column_roles"},
        {"kind": "data_shape_and_relationships"},
        {"kind": "sampled_value_relationship_degree"},
    ]

    result = assess_evidence_confidence(evidence, sampled_rows=8)

    assert result["evidence_family_count"] == 4
    assert result["level"] == "low"
    assert result["score"] == 0.44
    assert result["calibrated_probability"] is False
    assert any("not a calibrated probability" in item for item in result["limitations"])


def test_validation_increases_evidence_strength_but_conflicts_reduce_it():
    evidence = [
        {"kind": "object_name_tokens"},
        {"kind": "semantic_column_roles"},
        {"kind": "sampled_value_semantics"},
        {"kind": "data_shape_and_relationships"},
    ]

    validated = assess_evidence_confidence(
        evidence, sampled_rows=20, validated=True,
    )
    contradicted = assess_evidence_confidence(
        evidence, sampled_rows=20, validated=True,
        contradictions=["Observed cardinality conflicts with proposed role"],
    )

    assert validated["level"] == "high"
    assert contradicted["score"] == validated["score"] - 0.15
    assert contradicted["level"] == "medium"


def test_single_evidence_family_never_produces_medium_or_high_confidence():
    result = assess_evidence_confidence(
        [{"kind": "object_name_tokens"}], sampled_rows=100, validated=True,
    )

    assert result["level"] == "low"
    assert result["evidence_family_count"] == 1
