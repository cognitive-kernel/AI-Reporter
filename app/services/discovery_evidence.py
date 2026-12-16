"""Independent discovery evidence assembly implementation."""

def attach_relationship_evidence(analysis, profile, snapshot, connection=None, timeout=30):
    from app.analysis.relationship_graph import build_relationship_evidence

    identity_map = {
        (str(value.get("schema") or "").casefold(),
         str(value.get("table") or "").casefold()): table_id
        for table_id, value in profile.get("table_identity_map", {}).items()
    }
    candidate_ids = {
        str(item.get("table_id"))
        for item in analysis.get("tables", [])
        if isinstance(item, dict) and item.get("table_id")
    }
    analysis["relationship_evidence"] = build_relationship_evidence(
        snapshot, identity_map, candidate_ids, max_hops=4, max_paths=200,
        data_relationships=profile.get("data_relationships"),
    )
    from app.analysis.unconstrained_relationships import (
        discover_unconstrained_relationships,
    )
    analysis["unconstrained_relationship_evidence"] = (
        discover_unconstrained_relationships(
            profile, candidate_ids, max_pairs=200, snapshot=snapshot
        )
    )
    analysis["sampled_value_relationship_evidence"] = profile.get(
        "data_relationships",
        {"relationships": [], "raw_values_disclosed": False},
    )
    if not analysis.get("business_concept_evidence"):
        from app.analysis.business_concepts import discover_business_concepts
        analysis["business_concept_evidence"] = discover_business_concepts(profile, snapshot)
    if connection is not None:
        from app.analysis.business_concept_validator import (
            validate_business_concept_candidates,
        )
        analysis["business_concept_validation"] = (
            validate_business_concept_candidates(
                connection,
                analysis["business_concept_evidence"],
                profile,
                snapshot,
                timeout=timeout,
            )
        )
    from app.analysis.business_glossary import build_business_glossary
    analysis["business_glossary"] = build_business_glossary(
        analysis["business_concept_evidence"]
    )
    from app.analysis.structural_roles import discover_structural_roles
    analysis["structural_role_evidence"] = discover_structural_roles(
        profile, snapshot, candidate_ids
    )
    return analysis

