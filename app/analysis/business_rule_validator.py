"""Read-only validation of database-declared relational constraints."""
from collections import defaultdict


def _quote(value):
    value = str(value or "")
    if not value or any(char in value for char in "\x00\r\n"):
        raise ValueError("Invalid catalog identifier")
    return "[" + value.replace("]", "]]") + "]"


def _catalog_identity_set(snapshot):
    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    return {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("table_name") or "").casefold())
        for item in catalog.get("table_details", [])
        if item.get("schema_name") and item.get("table_name")
    }


def validate_database_constraints(connection, snapshot, timeout=30, max_constraints=100):
    """Check untrusted/disabled FKs with anti-join counts; never read raw rows."""
    if timeout < 1 or max_constraints < 1:
        raise ValueError("timeout and max_constraints must be positive")

    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    identities = _catalog_identity_set(snapshot)
    columns = defaultdict(set)
    for item in catalog.get("columns", []):
        key = (str(item.get("schema_name") or "").casefold(),
               str(item.get("object_name") or "").casefold())
        if item.get("column_name"):
            columns[key].add(str(item["column_name"]).casefold())

    grouped = defaultdict(list)
    for item in catalog.get("foreign_keys", []):
        name = str(item.get("foreign_key_name") or "")
        if name:
            grouped[name].append(item)

    results = []
    cursor = None
    try:
        for name, parts in list(grouped.items())[:max_constraints]:
            first = parts[0]
            parent = (str(first.get("parent_schema") or ""),
                      str(first.get("parent_table") or ""))
            referenced = (str(first.get("referenced_schema") or ""),
                          str(first.get("referenced_table") or ""))
            parent_key = tuple(value.casefold() for value in parent)
            referenced_key = tuple(value.casefold() for value in referenced)
            disabled = any(bool(part.get("is_disabled")) for part in parts)
            untrusted = any(bool(part.get("is_not_trusted")) for part in parts)
            if not disabled and not untrusted:
                results.append({
                    "constraint": name, "kind": "FOREIGN_KEY",
                    "status": "trusted_and_enabled", "violation_count": 0,
                    "validated": True, "validation_source": "sql_server_constraint_metadata",
                })
                continue
            if (parent_key not in identities or referenced_key not in identities or
                    any(
                        str(part.get("parent_column") or "").casefold()
                        not in columns[parent_key] or
                        str(part.get("referenced_column") or "").casefold()
                        not in columns[referenced_key]
                        for part in parts
                    )):
                results.append({
                    "constraint": name, "kind": "FOREIGN_KEY",
                    "status": "insufficient_catalog_evidence", "validated": False,
                })
                continue

            parent_columns = [str(part["parent_column"]) for part in parts]
            referenced_columns = [str(part["referenced_column"]) for part in parts]
            nonnull = " AND ".join("p." + _quote(value) + " IS NOT NULL"
                                   for value in parent_columns)
            equality = " AND ".join(
                "p." + _quote(left) + " = r." + _quote(right)
                for left, right in zip(parent_columns, referenced_columns, strict=True)
            )
            sql = (
                "SELECT COUNT_BIG(*) AS [violation_count] FROM " +
                _quote(parent[0]) + "." + _quote(parent[1]) + " AS p WHERE " +
                nonnull + " AND NOT EXISTS (SELECT 1 FROM " +
                _quote(referenced[0]) + "." + _quote(referenced[1]) +
                " AS r WHERE " + equality + ")"
            )
            try:
                if cursor is None:
                    cursor = connection.cursor()
                cursor.timeout = timeout
                cursor.execute(sql)
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("constraint validation returned no row")
                violations = int(row[0] or 0)
                results.append({
                    "constraint": name, "kind": "FOREIGN_KEY",
                    "status": "no_orphans" if violations == 0 else "orphan_rows_found",
                    "violation_count": violations, "validated": violations == 0,
                    "disabled": disabled, "not_trusted": untrusted,
                    "sql": sql,
                })
            except Exception as exc:
                results.append({
                    "constraint": name, "kind": "FOREIGN_KEY",
                    "status": "query_failed", "validated": False,
                    "error_type": type(exc).__name__,
                })

        for item in catalog.get("check_constraints", [])[:max_constraints]:
            disabled = bool(item.get("is_disabled"))
            untrusted = bool(item.get("is_not_trusted"))
            results.append({
                "constraint": item.get("name"),
                "kind": "CHECK",
                "status": ("requires_manual_review" if disabled or untrusted
                           else "trusted_and_enabled"),
                "disabled": disabled,
                "not_trusted": untrusted,
                "validated": False,
                "validation_source": "sql_server_constraint_metadata",
                "limitations": "CHECK expression semantics are not evaluated by this validator.",
            })
    finally:
        if cursor is not None:
            cursor.close()

    return {
        "method": "database_constraint_integrity_validation_v1",
        "result_count": len(results),
        "results": results,
        "raw_values_disclosed": False,
    }
