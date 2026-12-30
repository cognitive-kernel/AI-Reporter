"""Confidence assessment helpers for column and relationship hypotheses.

The scores are transparent evidence-strength indices, not calibrated probabilities.
This module is independent of database engines and business-specific schemas.
"""
from app.analysis.evidence_confidence import assess_evidence_confidence


_DATE_TYPES = {
    "date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time",
}
_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}
_TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}


def assess_relationship_hypothesis(link):
    """Assess one inferred relationship using independent metadata and validation."""
    link = link if isinstance(link, dict) else {}
    evidence = []
    left = link.get("from_table") or {}
    right = link.get("to_table") or {}
    if link.get("evidence_type") == "sampled_value_overlap" or int(
        link.get("shared_distinct_value_count") or 0
    ) > 0:
        evidence.append({"kind": "sampled_value_overlap"})
    if (left.get("data_type") and right.get("data_type")
            and str(left["data_type"]).casefold()
            == str(right["data_type"]).casefold()):
        evidence.append({"kind": "compatible_data_types"})
    if (left.get("distinct_ratio") is not None
            and right.get("distinct_ratio") is not None):
        evidence.append({"kind": "column_cardinality"})
    validation = link.get("validation") or {}
    status = link.get("validation_status")
    validated = (
        link.get("verified") is True
        and link.get("validation_scope") == "full_table"
        and status == "validated_full_scope_read_only_join"
    )
    contradictions = []
    if int(link.get("max_shared_value_fanout") or 0) > 2:
        contradictions.append("shared_values_have_high_cross_column_fanout")
    for key in ("left_to_right_orphan_count", "right_to_left_orphan_count"):
        if int(validation.get(key) or 0) > 0:
            contradictions.append(key)
    if validated:
        evidence.append({"kind": "read_only_validation"})
    sampled_rows = max(
        int(validation.get("left_sample_distinct_count") or 0),
        int(validation.get("right_sample_distinct_count") or 0),
        int(left.get("distinct_count") or 0),
        int(right.get("distinct_count") or 0),
        int(link.get("shared_distinct_value_count") or 0),
    )
    assessment = assess_evidence_confidence(
        evidence, sampled_rows=sampled_rows, validated=validated,
        contradictions=contradictions,
    )
    return {
        "confidence": assessment["level"],
        "confidence_score": assessment["score"],
        "confidence_assessment": assessment,
        "confidence_evidence_kinds": sorted({item["kind"] for item in evidence}),
    }


def assess_column_role_hypothesis(column, role=None):
    """Compatibility shim: generic statistics cannot validate a predefined role."""
    column = column if isinstance(column, dict) else {}
    non_null = column.get("sample_non_null_count")
    evidence = []
    if non_null is not None:
        evidence.append({"kind": "sample_coverage"})
    if (column.get("sample_distinct_count") is not None
            or column.get("sample_distinct_ratio") is not None):
        evidence.append({"kind": "column_cardinality"})
    if column.get("sample_min") is not None or column.get("sample_max") is not None:
        evidence.append({"kind": "observed_value_range"})
    if column.get("sample_value_kinds"):
        evidence.append({"kind": "sampled_value_pattern_distribution"})
    assessment = assess_evidence_confidence(
        evidence, sampled_rows=max(0, int(non_null or 0)), validated=False,
    )
    return {
        "confidence": "unverified",
        "confidence_score": assessment["score"],
        "confidence_assessment": assessment,
        "evidence_kinds": sorted({item["kind"] for item in evidence}),
        "requested_role": str(role or ""),
        "role_assessed": False,
        "reason": "No predefined role taxonomy is used; business meaning requires open-vocabulary analysis and independent validation.",
    }
