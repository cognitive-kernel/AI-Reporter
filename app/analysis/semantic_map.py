"""Versioned, persistent semantic map assembled from database evidence."""

VERSION = "semantic_map_v30_qwen3_reasoning_budget_case_aggregate"


def build_semantic_map(
    profile, snapshot=None, ollama=None, model=None, progress_callback=None,
    checkpoint_load=None, checkpoint_save=None, max_batches=None,
):
    """Build a reusable evidence index without retaining raw sampled cell values."""
    profile = profile if isinstance(profile, dict) else {}
    identities = profile.get("table_identity_map", {})
    tables = []
    for item in profile.get("tables", []):
        if not isinstance(item, dict):
            continue
        table_id = str(item.get("table_id") or "")
        identity = identities.get(table_id, {})
        columns = []
        for column in item.get("columns", []):
            if not isinstance(column, dict):
                continue
            columns.append({
                "column": column.get("column"),
                "data_type": column.get("data_type"),
                "semantic_roles": [],
                "sample_value_semantics": column.get("sample_value_semantics", {}),
                "sample_value_kinds": column.get("sample_value_kinds", {}),
                "sample_non_null_count": column.get("sample_non_null_count"),
                "sample_null_ratio": column.get("sample_null_ratio"),
                "sample_distinct_count": column.get("sample_distinct_count"),
                "sample_distinct_ratio": column.get("sample_distinct_ratio"),
                "sample_min": column.get("sample_min"),
                "sample_max": column.get("sample_max"),
                "sample_mean": column.get("sample_mean"),
                "sample_min_length": column.get("sample_min_length"),
                "sample_max_length": column.get("sample_max_length"),
            })
        tables.append({
            "table_id": table_id,
            "schema": identity.get("schema") or item.get("schema"),
            "table": identity.get("table") or item.get("table"),
            "column_count": item.get("column_count"),
            "profiled_column_count": item.get("profiled_column_count"),
            "sampled_rows": item.get("sampled_rows"),
            "approximate_row_count": item.get("approximate_row_count"),
            "declared_relationship_count": item.get("relationship_count", 0),
            "columns": columns,
        })

    from app.analysis.business_concepts import discover_business_concepts
    from app.analysis.structural_roles import discover_structural_roles
    from app.analysis.data_shape_roles import discover_data_shape_roles
    from app.analysis.data_quality import analyze_profile_quality

    concepts = discover_business_concepts(profile, snapshot, ollama=ollama, model=model, progress_callback=progress_callback, checkpoint_load=checkpoint_load, checkpoint_save=checkpoint_save,
        max_batches=max_batches)
    column_roles_by_name = {}
    for hypothesis in concepts.get("hypotheses", []):
        if not isinstance(hypothesis, dict):
            continue
        table_id = str(hypothesis.get("table_id") or "")
        for role in hypothesis.get("column_roles", []):
            if isinstance(role, dict) and role.get("column") and role.get("role"):
                key = (table_id, str(role["column"]).casefold())
                column_roles_by_name.setdefault(key, []).append({
                    "role": str(role["role"])[:100],
                    "confidence": role.get("confidence") or "low",
                    "reason": str(role.get("reason") or "")[:500],
                    "source": "local_ollama_hypothesis",
                    "validated": False,
                })
    for table in tables:
        table_id = str(table.get("table_id") or "")
        for column in table.get("columns", []):
            key = (table_id, str(column.get("column") or "").casefold())
            column["semantic_roles"] = column_roles_by_name.get(key, [])
    structural = discover_structural_roles(profile, snapshot)
    data_shapes = discover_data_shape_roles(profile)
    from app.analysis.document_lifecycle import discover_document_lifecycle
    document_lifecycle = discover_document_lifecycle(profile, snapshot)
    data_quality = analyze_profile_quality(profile)
    source_relationships = profile.get("data_relationships") or {}
    relationship_fields = (
        "from_table_id", "to_table_id", "from_table", "to_table",
        "evidence_type", "shared_distinct_value_count",
        "smaller_sample_coverage", "larger_sample_coverage",
        "max_shared_value_fanout", "validation_ambiguity",
        "confidence", "confidence_score", "confidence_assessment",
        "confidence_evidence_kinds", "verified", "sample_validation_passed",
        "validation_scope", "validation_status",
        "validation", "full_table_validation", "full_table_verified",
        "static_sql_join_evidence", "independent_static_sql_join",
        "full_table_validation_status", "full_table_validation_error_type",
        "limitations",
    )
    endpoint_fields = {"schema", "table", "column", "data_type", "distinct_count", "distinct_ratio"}
    relationships = []
    for item in source_relationships.get("relationships", []):
        if not isinstance(item, dict):
            continue
        safe_item = {
            key: value for key, value in item.items()
            if key in relationship_fields and key not in {"from_table", "to_table"}
        }
        for endpoint in ("from_table", "to_table"):
            value = item.get(endpoint)
            if isinstance(value, dict):
                safe_item[endpoint] = {
                    key: value[key] for key in endpoint_fields if key in value
                }
        relationships.append(safe_item)
    data_relationships = {
        "relationships": relationships,
        "truncated": bool(source_relationships.get("truncated", False)),
        "candidate_pair_count": source_relationships.get("candidate_pair_count", 0),
        "method": source_relationships.get("method"),
        "raw_values_disclosed": False,
        "full_table_validation_attempted_count": source_relationships.get("full_table_validation_attempted_count", 0),
        "full_table_validated_relationship_count": source_relationships.get("full_table_validated_relationship_count", 0),
        "full_table_validation_truncated": bool(source_relationships.get("full_table_validation_truncated", False)),
        "full_table_validation_method": source_relationships.get("full_table_validation_method"),
    }
    return {
        "method": VERSION,
        "profile_version": profile.get("method"),
        "tables": tables,
        "business_concept_evidence": concepts,
        "structural_role_evidence": structural,
        "data_shape_evidence": data_shapes,
        "document_lifecycle_evidence": document_lifecycle,
        "data_quality_evidence": data_quality,
        "data_relationship_evidence": data_relationships,
        "table_count": len(tables),
        "business_concept_hypothesis_count": concepts.get("hypothesis_count", 0),
        "structural_hypothesis_count": structural.get("hypothesis_count", 0),
        "data_shape_hypothesis_count": data_shapes.get("hypothesis_count", 0),
        "data_relationship_count": len(data_relationships.get("relationships", [])),
        "raw_values_disclosed": False,
    }
