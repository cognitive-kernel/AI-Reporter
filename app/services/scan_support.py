"""Pure scan and database identity helpers shared across application boundaries."""
import hashlib
import json


def database_identity(request):
    """Return a stable database identity from API models or registry profiles."""
    get_value = request.get if isinstance(request, dict) else lambda key: getattr(request, key)
    return {
        "host": get_value("host").casefold(),
        "port": get_value("port"),
        "database": get_value("database"),
    }


def validate_business_rule_definition(snapshot, definition):
    """Bind a declarative rule to one exact table and its current catalog columns."""
    scope = definition.get("scope") if isinstance(definition, dict) else None
    if not isinstance(scope, dict):
        raise ValueError("business_rule_scope_required")
    schema_key = str(scope.get("schema") or "").casefold()
    table_key = str(scope.get("table") or "").casefold()
    catalog = (snapshot or {}).get("catalog", {})
    table_exists = any(
        str(item.get("schema_name") or "").casefold() == schema_key
        and str(item.get("name") or item.get("table_name") or "").casefold() == table_key
        for item in catalog.get("objects", []) + catalog.get("table_details", [])
        if isinstance(item, dict)
    )
    if not table_exists:
        raise ValueError("business_rule_scope_not_in_current_catalog")
    available_columns = {
        str(item.get("column_name")): str(item.get("data_type") or "").casefold()
        for item in catalog.get("columns", [])
        if isinstance(item, dict)
        and str(item.get("schema_name") or "").casefold() == schema_key
        and str(item.get("object_name") or "").casefold() == table_key
        and item.get("column_name")
    }
    from app.analysis.business_rule_dsl import validate_business_rule_dsl
    return validate_business_rule_dsl(definition, available_columns)


def public_business_concept_evidence(evidence):
    """Expose compact hypothesis evidence without returning the full database profile."""
    if not isinstance(evidence, dict):
        return {}
    public_fields = (
        "method", "status", "model", "hypotheses", "concepts",
        "hypothesis_count", "validated_concept_count", "raw_values_disclosed",
        "attempted_batch_count", "successful_batch_count", "candidate_table_count",
        "available_batch_count", "processed_batch_count",
        "selection", "limitations", "errors", "independent_validation",
        "inference_status", "validation_status",
    )
    return {key: evidence[key] for key in public_fields if key in evidence}


def catalog_fingerprint(snapshot):
    """Stable structural fingerprint used to version the local knowledge index."""
    catalog = (snapshot or {}).get("catalog") or {}
    encoded = json.dumps(catalog, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def semantic_map_version_current(index):
    """Avoid reusing semantic evidence produced by an older inference pipeline."""
    if not isinstance(index, dict):
        return False
    profile = index.get("profile") or {}
    profile_version = profile.get("method")
    if not isinstance(profile_version, str) or not profile_version:
        return False
    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
    expected = f"{SEMANTIC_MAP_VERSION}:{profile_version}"
    return index.get("semantic_map_version") == expected


def deep_profile_queue_complete(profile):
    """A local index is reusable only when every eligible deep-profile unit is complete."""
    deep_profile = profile.get("deep_profile") if isinstance(profile, dict) else None
    if not isinstance(deep_profile, dict):
        return False
    try:
        deep_complete = int(deep_profile.get("pending_table_count")) == 0
    except (TypeError, ValueError):
        return False
    if not deep_complete:
        return False
    view_profile = profile.get("view_profile_summary")
    if not isinstance(view_profile, dict):
        return False
    try:
        views_complete = (
            not bool(view_profile.get("truncated"))
            and int(view_profile.get("failed_view_count") or 0) == 0
            and int(view_profile.get("profiled_view_count") or 0)
            == int(view_profile.get("total_view_count") or 0)
        )
    except (TypeError, ValueError):
        return False
    return views_complete


def has_complete_change_tracking(snapshot):
    """Only trust a no-reprofile cache hit when SQL Server tracks every user table."""
    rows = ((snapshot or {}).get("catalog") or {}).get("change_tracking") or []
    if not rows or not isinstance(rows[0], dict):
        return False
    state = rows[0]
    try:
        tracked = int(state.get("tracked_table_count") or 0)
        total = int(state.get("user_table_count") or 0)
    except (TypeError, ValueError):
        return False
    return state.get("current_version") is not None and tracked == total


# Temporary compatibility aliases for callers migrating from the private helper names.
_database_identity = database_identity
_validate_business_rule_definition = validate_business_rule_definition
_public_business_concept_evidence = public_business_concept_evidence
_catalog_fingerprint = catalog_fingerprint
_semantic_map_version_current = semantic_map_version_current
_deep_profile_queue_complete = deep_profile_queue_complete
_has_complete_change_tracking = has_complete_change_tracking
