"""Evidence-family confidence assessment for database discovery hypotheses.

Scores are transparent evidence-strength indices, not calibrated probabilities.
The module has no database, SQL Server, or business-domain dependencies.
"""

_FAMILY_BY_KIND = {
    "object_name_tokens": "naming",
    "semantic_column_roles": "column_semantics",
    "sampled_value_semantics": "value_semantics",
    "sampled_type_shape": "structural_shape",
    "data_shape_and_relationships": "structural_shape",
    "sampled_relationship_topology": "relationship_topology",
    "foreign_key_degree": "relationship_topology",
    "sampled_value_relationship_degree": "relationship_topology",
    "bounded_sample_coverage": "sample_coverage",
    "read_only_validation": "live_validation",
    "business_rule_validation": "business_rule_validation",
    "independent_cross_check": "independent_cross_check",
    "sampled_value_overlap": "value_overlap",
    "compatible_data_types": "type_compatibility",
    "sample_coverage": "sample_coverage",
    "column_cardinality": "cardinality",
    "column_value_semantics": "value_semantics",
}


def assess_evidence_confidence(
    evidence, sampled_rows=0, validated=False, contradictions=None,
):
    """Return a reproducible confidence index and its explicit limitations."""
    evidence = [item for item in (evidence or []) if isinstance(item, dict)]
    families = sorted({
        _FAMILY_BY_KIND.get(str(item.get("kind") or ""), str(item.get("kind") or ""))
        for item in evidence
        if item.get("kind")
    })
    rows = max(0, int(sampled_rows or 0))
    conflicts = [str(item) for item in (contradictions or [])]
    family_score = min(0.60, len(families) * 0.10)
    sample_score = min(0.10, rows / 20.0 * 0.10)
    validation_score = 0.25 if validated else 0.0
    contradiction_penalty = min(0.30, len(conflicts) * 0.15)
    score = round(max(0.0, min(
        1.0, family_score + sample_score + validation_score - contradiction_penalty
    )), 3)

    if score >= 0.75 and validated and len(families) >= 4 and not conflicts:
        level = "high"
    elif score >= 0.50 and len(families) >= 3:
        level = "medium"
    else:
        level = "low"

    limitations = []
    if not validated:
        limitations.append("No independent live validation has confirmed this hypothesis.")
    if rows < 10:
        limitations.append("The bounded sample is small and may not represent the full table.")
    if len(families) < 3:
        limitations.append("Fewer than three independent evidence families are available.")
    if conflicts:
        limitations.append("Contradictory evidence reduces the confidence index.")
    limitations.append("The score is an evidence-strength index, not a calibrated probability.")

    return {
        "score": score,
        "level": level,
        "validated": bool(validated),
        "evidence_family_count": len(families),
        "evidence_families": families,
        "sampled_rows": rows,
        "contradiction_count": len(conflicts),
        "calibrated_probability": False,
        "limitations": limitations,
    }
