"""Safe planning primitives for SQL Server Change Tracking based profile refreshes.

This module deliberately does not own scan orchestration or persistence. It
provides deterministic, bounded helpers that can be tested without SQL Server.
"""
import hashlib
import json


def quote_identifier(value):
    """Quote one SQL Server identifier; never accept an arbitrary SQL fragment."""
    value = str(value or "")
    if not value or any(char in value for char in "\x00\r\n"):
        raise ValueError("Invalid SQL Server identifier")
    return "[" + value.replace("]", "]]") + "]"


def table_key(schema_name, table_name):
    schema = str(schema_name or "").strip()
    table = str(table_name or "").strip()
    if not schema or not table:
        raise ValueError("Table identity is incomplete")
    return schema.casefold(), table.casefold()


def _rows(snapshot, area):
    return (((snapshot or {}).get("catalog") or {}).get(area) or [])


def _catalog_fingerprint(snapshot):
    catalog = (snapshot or {}).get("catalog") or {}
    encoded = json.dumps(catalog, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_unavailable(snapshot, area):
    unavailable = (snapshot or {}).get("unavailable") or []
    for item in unavailable:
        if isinstance(item, dict):
            label = " ".join(str(value) for value in item.values())
        else:
            label = str(item)
        normalized = label.casefold().replace(" ", "_")
        if area.casefold() in normalized:
            return True
    return False


def table_metadata_fingerprints(snapshot):
    """Fingerprint metadata that can change the meaning or shape of one table."""
    grouped = {}
    areas = {
        "table_details": lambda row: (row.get("schema_name"), row.get("table_name")),
        "columns": lambda row: (row.get("schema_name"), row.get("object_name")),
        "primary_keys": lambda row: (row.get("schema_name"), row.get("table_name")),
        "unique_constraints": lambda row: (row.get("schema_name"), row.get("table_name")),
        "check_constraints": lambda row: (row.get("schema_name"), row.get("table_name")),
        "default_constraints": lambda row: (row.get("schema_name"), row.get("table_name")),
        "indexes": lambda row: (row.get("schema_name"), row.get("table_name")),
    }
    for area, identity in areas.items():
        for row in _rows(snapshot, area):
            if not isinstance(row, dict):
                continue
            try:
                key = table_key(*identity(row))
            except ValueError:
                continue
            normalized_row = dict(row)
            if area == "table_details":
                normalized_row.pop("approximate_row_count", None)
            grouped.setdefault(key, {}).setdefault(area, []).append(normalized_row)

    # A foreign key changes the relational meaning of both endpoint tables.
    for row in _rows(snapshot, "foreign_keys"):
        if not isinstance(row, dict):
            continue
        endpoints = (
            (row.get("parent_schema"), row.get("parent_table")),
            (row.get("referenced_schema"), row.get("referenced_table")),
        )
        for endpoint in endpoints:
            try:
                key = table_key(*endpoint)
            except ValueError:
                continue
            grouped.setdefault(key, {}).setdefault("foreign_keys", []).append(row)

    fingerprints = {}
    for key, metadata in grouped.items():
        payload = json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str)
        fingerprints[key] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return fingerprints


def tracking_state(snapshot):
    if _is_unavailable(snapshot, "change_tracking"):
        return None
    rows = _rows(snapshot, "change_tracking")
    if not rows or not isinstance(rows[0], dict):
        return None
    state = rows[0]
    try:
        version = int(state.get("current_version"))
        tracked = int(state.get("tracked_table_count"))
        total = int(state.get("user_table_count"))
    except (TypeError, ValueError):
        return None
    if version < 0 or tracked != total:
        return None
    return state


def tracking_tables(snapshot):
    if _is_unavailable(snapshot, "change_tracking_tables"):
        return None
    result = {}
    for row in _rows(snapshot, "change_tracking_tables"):
        if not isinstance(row, dict):
            return None
        try:
            key = table_key(row.get("schema_name"), row.get("table_name"))
            object_id = int(row.get("object_id"))
            minimum = int(row.get("min_valid_version"))
        except (TypeError, ValueError):
            return None
        if object_id <= 0 or minimum < 0 or key in result:
            return None
        result[key] = {
            "schema_name": str(row["schema_name"]),
            "table_name": str(row["table_name"]),
            "object_id": object_id,
            "min_valid_version": minimum,
        }
    return result


# Backward-compatible aliases for existing callers; new code must use the public API.
_tracking_state = tracking_state
_tracking_tables = tracking_tables


def detect_changed_table_ids(connection, tracked_tables, previous_version,
                             batch_size=100, timeout=5):
    """Read only whether each tracked table changed, using bounded UNION batches."""
    previous_version = int(previous_version)
    batch_size = int(batch_size)
    if previous_version < 0 or batch_size < 1 or timeout < 1:
        raise ValueError("Invalid Change Tracking query limits")
    entries = list((tracked_tables or {}).values())
    changed = set()
    if not entries:
        return changed

    old_timeout = getattr(connection, "timeout", None)
    connection.timeout = timeout
    cursor = connection.cursor()
    try:
        for offset in range(0, len(entries), batch_size):
            batch = entries[offset:offset + batch_size]
            statements = []
            parameters = []
            for item in batch:
                object_id = int(item["object_id"])
                table = (
                    quote_identifier(item["schema_name"]) + "."
                    + quote_identifier(item["table_name"])
                )
                statements.append(
                    f"SELECT CAST({object_id} AS int) AS object_id "
                    f"WHERE EXISTS (SELECT 1 FROM CHANGETABLE(CHANGES {table}, ?) AS CT)"
                )
                parameters.append(previous_version)
            cursor.execute(" UNION ALL ".join(statements), tuple(parameters))
            changed.update(int(row[0]) for row in cursor.fetchall())
    finally:
        cursor.close()
        connection.timeout = old_timeout
    return changed


def build_incremental_plan(current_snapshot, previous_snapshot, previous_state,
                           previous_profile, changed_object_ids):
    """Return a fail-closed incremental plan or an explicit full-scan reason."""
    current_tracking = _tracking_state(current_snapshot)
    if current_tracking is None:
        return {"mode": "full", "reason": "change_tracking_unavailable_or_incomplete"}
    if not isinstance(previous_state, dict):
        return {"mode": "full", "reason": "checkpoint_missing"}
    checkpoint_fingerprint = previous_state.get("catalog_fingerprint")
    if (
        not isinstance(checkpoint_fingerprint, str)
        or checkpoint_fingerprint != _catalog_fingerprint(previous_snapshot)
    ):
        return {"mode": "full", "reason": "checkpoint_catalog_fingerprint_mismatch"}
    try:
        previous_version = int(previous_state["current_version"])
        current_version = int(current_tracking["current_version"])
    except (KeyError, TypeError, ValueError):
        return {"mode": "full", "reason": "checkpoint_invalid"}
    if current_version < previous_version:
        return {"mode": "full", "reason": "change_tracking_version_regressed"}
    if (
        (previous_snapshot or {}).get("module_analysis")
        != (current_snapshot or {}).get("module_analysis")
        or _rows(previous_snapshot, "modules") != _rows(current_snapshot, "modules")
        or _rows(previous_snapshot, "triggers") != _rows(current_snapshot, "triggers")
    ):
        return {"mode": "full", "reason": "database_module_metadata_changed"}
    previous_tracking = _tracking_state(previous_snapshot)
    if previous_tracking is None or int(previous_tracking["current_version"]) != previous_version:
        return {"mode": "full", "reason": "checkpoint_snapshot_version_mismatch"}

    previous_tables = {}
    for item in previous_state.get("tables") or []:
        try:
            key = table_key(item.get("schema_name"), item.get("table_name"))
            object_id = int(item.get("object_id"))
            minimum = int(item.get("min_valid_version"))
        except (AttributeError, TypeError, ValueError):
            return {"mode": "full", "reason": "checkpoint_table_metadata_invalid"}
        if key in previous_tables or object_id <= 0 or minimum < 0:
            return {"mode": "full", "reason": "checkpoint_table_metadata_ambiguous"}
        previous_tables[key] = {"object_id": object_id, "min_valid_version": minimum}

    previous_snapshot_tables = _tracking_tables(previous_snapshot)
    if previous_snapshot_tables is None or {
        key: value["object_id"] for key, value in previous_snapshot_tables.items()
    } != {
        key: value["object_id"] for key, value in previous_tables.items()
    }:
        return {"mode": "full", "reason": "checkpoint_snapshot_table_mismatch"}

    current_tables = _tracking_tables(current_snapshot)
    if current_tables is None:
        return {"mode": "full", "reason": "change_tracking_table_metadata_invalid"}
    if len(current_tables) != int(current_tracking["user_table_count"]):
        return {"mode": "full", "reason": "change_tracking_table_coverage_mismatch"}
    if previous_version and any(
        item["min_valid_version"] > previous_version
        for key, item in current_tables.items() if key in previous_tables
    ):
        return {"mode": "full", "reason": "change_tracking_checkpoint_expired"}

    if not isinstance(previous_profile, dict) or previous_profile.get("profile_scope") != "full_catalog":
        return {"mode": "full", "reason": "previous_profile_not_complete"}
    if (
        previous_profile.get("table_truncated")
        or previous_profile.get("budget_exhausted")
        or previous_profile.get("failed_table_count")
    ):
        return {"mode": "full", "reason": "previous_profile_incomplete"}
    try:
        profiled_count = int(previous_profile.get("profiled_table_count") or 0)
        indexed_count = int(previous_profile.get("indexed_table_count") or 0)
        total_count = int(previous_profile.get("total_table_count") or -1)
    except (TypeError, ValueError):
        return {"mode": "full", "reason": "previous_profile_table_coverage_invalid"}
    if profiled_count != total_count or indexed_count != total_count:
        return {"mode": "full", "reason": "previous_profile_table_coverage_mismatch"}
    if total_count != len(_rows(previous_snapshot, "table_details")):
        return {"mode": "full", "reason": "previous_profile_catalog_count_mismatch"}
    if len(_rows(current_snapshot, "table_details")) != len(current_tables):
        return {"mode": "full", "reason": "current_catalog_table_coverage_mismatch"}

    old_fingerprints = table_metadata_fingerprints(previous_snapshot)
    new_fingerprints = table_metadata_fingerprints(current_snapshot)
    old_keys, new_keys = set(previous_tables), set(current_tables)
    new_tables = new_keys - old_keys
    deleted_tables = old_keys - new_keys
    changed_ids = {int(value) for value in (changed_object_ids or ())}
    changed_tables = set()
    for key in old_keys & new_keys:
        old = previous_tables[key]
        new = current_tables[key]
        if old["object_id"] != new["object_id"]:
            changed_tables.add(key)
        elif new["object_id"] in changed_ids:
            changed_tables.add(key)
        elif old_fingerprints.get(key) != new_fingerprints.get(key):
            changed_tables.add(key)

    selected = new_tables | changed_tables
    return {
        "mode": "incremental",
        "previous_version": previous_version,
        "current_version": current_version,
        "profile_table_keys": sorted(
            [(current_tables[key]["schema_name"], current_tables[key]["table_name"])
             for key in selected],
            key=lambda item: (item[0].casefold(), item[1].casefold()),
        ),
        "new_table_keys": sorted(new_tables),
        "changed_table_keys": sorted(changed_tables),
        "deleted_table_keys": sorted(deleted_tables),
        "unchanged_table_keys": sorted(old_keys & new_keys - selected),
        "current_table_states": list(current_tables.values()),
        "relationships_must_be_rebuilt": bool(selected or deleted_tables),
    }
