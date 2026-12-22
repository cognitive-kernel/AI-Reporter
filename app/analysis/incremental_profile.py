"""Deterministic merge of selected-table profiles into a full local index."""

import re
from copy import deepcopy


class IncrementalProfileMergeError(ValueError):
    """Raised when partial profile evidence cannot safely replace a full profile."""


def _identity(schema, table):
    return (str(schema or "").casefold(), str(table or "").casefold())


def _table_identity(item):
    return _identity(item.get("schema"), item.get("table"))


def _endpoint_identity(link, side, id_to_identity):
    table_id = str(link.get(f"{side}_table_id") or "")
    identity = id_to_identity.get(table_id)
    if identity:
        return identity
    endpoint = link.get(f"{side}_table") or {}
    return _identity(endpoint.get("schema"), endpoint.get("table"))


def _relationship_key(link, id_to_identity):
    left = _endpoint_identity(link, "from", id_to_identity)
    right = _endpoint_identity(link, "to", id_to_identity)
    left_column = str((link.get("from_table") or {}).get("column") or "").casefold()
    right_column = str((link.get("to_table") or {}).get("column") or "").casefold()
    return tuple(sorted(((left, left_column), (right, right_column))))


def merge_incremental_profiles(previous_profile, partial_profile, plan, current_snapshot):
    """Merge refreshed tables while explicitly marking cross-scope links incomplete.

    The caller must persist the result only after every selected table was
    successfully profiled. This function never treats partial relationship
    discovery as a complete database-wide relationship inventory.
    """
    if not isinstance(previous_profile, dict) or not isinstance(plan, dict):
        raise IncrementalProfileMergeError("missing_previous_profile_or_plan")
    if plan.get("mode") != "incremental":
        raise IncrementalProfileMergeError("incremental_plan_required")
    if previous_profile.get("profile_scope") != "full_catalog":
        raise IncrementalProfileMergeError("previous_profile_not_full_catalog")
    if (
        previous_profile.get("table_truncated")
        or previous_profile.get("budget_exhausted")
        or previous_profile.get("failed_table_count")
    ):
        raise IncrementalProfileMergeError("previous_profile_incomplete")
    try:
        previous_profiled_count = int(previous_profile.get("profiled_table_count") or 0)
        previous_indexed_count = int(previous_profile.get("indexed_table_count") or 0)
        previous_total_count = int(previous_profile.get("total_table_count") or 0)
    except (TypeError, ValueError):
        raise IncrementalProfileMergeError("previous_profile_coverage_invalid") from None
    if (
        previous_total_count <= 0
        or previous_profiled_count != previous_total_count
        or previous_indexed_count != previous_total_count
    ):
        raise IncrementalProfileMergeError("previous_profile_coverage_incomplete")

    catalog = (current_snapshot or {}).get("catalog") or {}
    catalog_tables = catalog.get("table_details") or []
    if not isinstance(catalog_tables, list):
        raise IncrementalProfileMergeError("current_catalog_tables_invalid")

    previous_tables = previous_profile.get("tables") or []
    previous_by_key = {}
    previous_id_to_identity = {}
    previous_id_numbers = set()
    for item in previous_tables:
        if not isinstance(item, dict):
            raise IncrementalProfileMergeError("previous_profile_table_invalid")
        key = _table_identity(item)
        if not all(key) or key in previous_by_key:
            raise IncrementalProfileMergeError("previous_profile_table_identity_invalid")
        table_id = str(item.get("table_id") or "")
        match = re.fullmatch(r"T(\\d+)", table_id, flags=re.IGNORECASE)
        if not match or table_id in previous_id_to_identity:
            raise IncrementalProfileMergeError("previous_profile_table_ids_invalid")
        numeric_id = int(match.group(1))
        if numeric_id in previous_id_numbers:
            raise IncrementalProfileMergeError("previous_profile_table_ids_invalid")
        previous_id_numbers.add(numeric_id)
        previous_by_key[key] = deepcopy(item)
        previous_id_to_identity[table_id] = key

    current_keys = []
    current_id_by_key = {}
    next_table_number = max(previous_id_numbers, default=0) + 1
    for item in catalog_tables:
        if not isinstance(item, dict):
            raise IncrementalProfileMergeError("current_catalog_table_invalid")
        key = _identity(item.get("schema_name"), item.get("table_name"))
        if not all(key) or key in current_id_by_key:
            raise IncrementalProfileMergeError("current_catalog_table_identity_invalid")
        current_keys.append(key)
        if key in previous_by_key:
            current_id_by_key[key] = str(previous_by_key[key]["table_id"])
        else:
            current_id_by_key[key] = f"T{next_table_number:05d}"
            next_table_number += 1

    if len(previous_by_key) != len(previous_tables):
        raise IncrementalProfileMergeError("previous_profile_duplicate_tables")

    new_keys = {_identity(*item) for item in plan.get("new_table_keys", [])}
    changed_keys = {_identity(*item) for item in plan.get("changed_table_keys", [])}
    deleted_keys = {_identity(*item) for item in plan.get("deleted_table_keys", [])}
    selected_keys = {_identity(*item) for item in plan.get("profile_table_keys", [])}
    expected_selected = new_keys | changed_keys

    if selected_keys != expected_selected:
        raise IncrementalProfileMergeError("incremental_plan_selected_keys_mismatch")
    if deleted_keys & set(current_keys):
        raise IncrementalProfileMergeError("deleted_table_still_in_current_catalog")
    if new_keys & set(previous_by_key) or changed_keys - set(previous_by_key):
        raise IncrementalProfileMergeError("incremental_plan_table_classification_invalid")
    if selected_keys - set(current_keys):
        raise IncrementalProfileMergeError("selected_table_missing_from_current_catalog")

    partial_profile = partial_profile if isinstance(partial_profile, dict) else {}
    partial_tables = partial_profile.get("tables") or []
    partial_by_key = {}
    for item in partial_tables:
        if not isinstance(item, dict):
            raise IncrementalProfileMergeError("partial_profile_table_invalid")
        key = _table_identity(item)
        if not all(key) or key in partial_by_key:
            raise IncrementalProfileMergeError("partial_profile_table_identity_invalid")
        partial_by_key[key] = deepcopy(item)
    if set(partial_by_key) != selected_keys:
        raise IncrementalProfileMergeError("partial_profile_does_not_cover_selected_tables")

    merged_by_key = {}
    for key in current_keys:
        if key in selected_keys:
            item = partial_by_key[key]
        else:
            item = previous_by_key.get(key)
            if item is None:
                raise IncrementalProfileMergeError("unchanged_table_missing_from_previous_profile")
        item["table_id"] = current_id_by_key[key]
        merged_by_key[key] = item

    current_id_to_identity = {
        current_id_by_key[key]: key for key in current_keys
    }
    unchanged_keys = set(current_keys) - selected_keys
    old_relationships = (
        (previous_profile.get("data_relationships") or {}).get("relationships") or []
    )
    partial_relationships = (
        (partial_profile.get("data_relationships") or {}).get("relationships") or []
    )

    merged_relationships = []
    seen_relationships = set()

    def add_relationship(link, source_id_map, allowed_keys):
        if not isinstance(link, dict):
            return
        left = _endpoint_identity(link, "from", source_id_map)
        right = _endpoint_identity(link, "to", source_id_map)
        if left not in allowed_keys or right not in allowed_keys:
            return
        if left not in current_id_by_key or right not in current_id_by_key:
            return
        item = deepcopy(link)
        item["from_table_id"] = current_id_by_key[left]
        item["to_table_id"] = current_id_by_key[right]
        identity = _relationship_key(item, current_id_to_identity)
        if identity in seen_relationships:
            return
        seen_relationships.add(identity)
        merged_relationships.append(item)

    # Old links are retained only when neither endpoint was refreshed/deleted.
    add_old_allowed = unchanged_keys & set(previous_by_key)
    for link in old_relationships:
        add_relationship(link, previous_id_to_identity, add_old_allowed)

    # Selected-only profiling can validate links among refreshed tables only.
    partial_id_map = {}
    for item in partial_tables:
        if item.get("table_id"):
            partial_id_map[str(item["table_id"])] = _table_identity(item)
    for link in partial_relationships:
        add_relationship(link, partial_id_map, selected_keys)

    failures = [
        item for item in (previous_profile.get("failures") or [])
        if _identity(item.get("schema"), item.get("table")) not in (selected_keys | deleted_keys)
    ]
    failures.extend(partial_profile.get("failures") or [])
    tables = [merged_by_key[key] for key in current_keys]
    data_relationships = {
        **deepcopy(previous_profile.get("data_relationships") or {}),
        **deepcopy(partial_profile.get("data_relationships") or {}),
        "relationships": merged_relationships,
        "relationship_coverage": {
            "complete": False,
            "status": "partial_revalidation_required",
            "preserved_scope": "unchanged_to_unchanged",
            "refreshed_scope": "selected_to_selected",
            "missing_scope": "selected_to_unchanged",
            "reason": "Partial profiling cannot revalidate links between refreshed and unchanged tables.",
        },
        "raw_values_disclosed": False,
    }
    table_identity_map = {
        current_id_by_key[key]: {
            "schema": tables[index].get("schema"),
            "table": tables[index].get("table"),
        }
        for index, key in enumerate(current_keys)
    }
    truncation_reasons = list(dict.fromkeys(
        list(previous_profile.get("truncation_reasons") or [])
        + list(partial_profile.get("truncation_reasons") or [])
    ))
    failed_table_count = sum(bool(item.get("profiling_error")) for item in tables)
    deep_profile = deepcopy(previous_profile.get("deep_profile") or {})
    partial_deep = partial_profile.get("deep_profile") or {}
    deep_profile.update({
        "candidate_table_count": sum(
            item.get("deep_profile_status") in {"sampled", "query_failed"}
            for item in tables
        ),
        "selected_table_count": sum(
            item.get("deep_profile_status") in {"sampled", "query_failed"}
            for item in tables
        ),
        "attempted_table_count": sum(
            item.get("deep_profile_status") == "sampled" for item in tables
        ),
        "failed_table_count": sum(
            item.get("deep_profile_status") == "query_failed" for item in tables
        ),
        "truncated": bool(
            deep_profile.get("truncated")
            or partial_deep.get("truncated")
            or any(item.get("deep_profile_columns_truncated") for item in tables)
        ),
    })
    return {
        **deepcopy(previous_profile),
        **deepcopy(partial_profile),
        "method": partial_profile.get("method") or previous_profile.get("method"),
        "profile_scope": "full_catalog",
        "total_table_count": len(current_keys),
        "indexed_table_count": len(tables),
        "selected_table_count": len(tables),
        "processed_table_count": len(tables),
        "profiled_table_count": sum(not item.get("profiling_error") for item in tables),
        "failed_table_count": failed_table_count,
        "failures": failures[:200],
        "tables": tables,
        "table_identity_map": table_identity_map,
        "data_relationships": data_relationships,
        "deep_profile": deep_profile,
        "column_truncated_table_count": sum(
            bool(item.get("column_profile_truncated")) for item in tables
        ),
        "relationship_sampling_truncated": bool(
            (previous_profile.get("relationship_sampling_truncated"))
            or (partial_profile.get("relationship_sampling_truncated"))
        ),
        "truncated": bool(truncation_reasons) or failed_table_count > 0,
        "truncation_reasons": truncation_reasons,
        "table_truncated": False,
        "raw_values_disclosed": False,
        "incremental_sync": {
            "mode": "incremental",
            "new_table_count": len(new_keys),
            "changed_table_count": len(changed_keys),
            "deleted_table_count": len(deleted_keys),
            "unchanged_table_count": len(unchanged_keys),
            "relationship_revalidation_required": True,
        },
    }
