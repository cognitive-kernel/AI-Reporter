"""Read-only validation of table existence, separate from business meaning."""
from app.sqlserver.query import execute_select


_DATE_TYPES = {
    "date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time",
}
_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}


def _quote(value):
    text = str(value or "")
    if not text or any(char in text for char in "\\x00\\r\\n"):
        raise ValueError("Invalid SQL identifier")
    return "[" + text.replace("]", "]]") + "]"


def validate_discovery_candidates(connection, analysis, profile, snapshot, timeout=30):
    """Check that model-selected catalog objects contain rows.

    A successful COUNT query proves only that the object is readable and non-empty.
    It does not validate the proposed business role or formula.
    """
    identity_map = profile.get("table_identity_map", {})
    profile_by_id = {
        str(row.get("table_id")): row
        for row in profile.get("tables", [])
        if isinstance(row, dict) and row.get("table_id")
    }
    catalog_tables = {
        (
            str(item.get("schema_name") or "").casefold(),
            str(item.get("table_name") or "").casefold(),
        )
        for item in snapshot.get("catalog", {}).get("table_details", [])
        if item.get("schema_name") and item.get("table_name")
    }
    foreign_keys = snapshot.get("catalog", {}).get("foreign_keys", [])
    checked, rejected = [], []

    for candidate in analysis.get("tables", [])[:10]:
        if not isinstance(candidate, dict):
            continue
        table_id = str(candidate.get("table_id") or "")
        identity = identity_map.get(table_id)
        table_profile = profile_by_id.get(table_id)
        if not identity or not table_profile:
            rejected.append({"table_id": table_id, "reason": "unknown_table_id"})
            continue

        schema, table = identity.get("schema"), identity.get("table")
        if not schema or not table:
            rejected.append({"table_id": table_id, "reason": "missing_identity"})
            continue
        if (str(schema).casefold(), str(table).casefold()) not in catalog_tables:
            rejected.append({"table_id": table_id, "reason": "not_in_current_catalog"})
            continue

        sql = f"SELECT COUNT_BIG(*) AS row_count FROM {_quote(schema)}.{_quote(table)}"
        try:
            result = execute_select(connection, sql, max_rows=1, timeout=timeout)
            row_count = int(result["rows"][0]["row_count"])
        except Exception as exc:
            rejected.append({
                "table_id": table_id,
                "reason": "live_query_failed",
                "error": type(exc).__name__,
            })
            continue

        columns = table_profile.get("columns", [])
        date_columns = [
            str(column.get("column"))
            for column in columns
            if str(column.get("data_type") or "").casefold() in _DATE_TYPES
        ]
        numeric_columns = [
            str(column.get("column"))
            for column in columns
            if str(column.get("data_type") or "").casefold() in _NUMERIC_TYPES
        ]
        fk_count = sum(
            1 for fk in foreign_keys
            if (
                str(fk.get("parent_schema") or "").casefold() == str(schema).casefold()
                and str(fk.get("parent_table") or "").casefold() == str(table).casefold()
            ) or (
                str(fk.get("referenced_schema") or "").casefold() == str(schema).casefold()
                and str(fk.get("referenced_table") or "").casefold() == str(table).casefold()
            )
        )
        evidence = {
            "row_count": row_count,
            "date_column_count": len(date_columns),
            "numeric_column_count": len(numeric_columns),
            "date_columns": date_columns[:10],
            "numeric_columns": numeric_columns[:10],
            "foreign_key_count": fk_count,
            "sampled_rows": table_profile.get("sampled_rows", 0),
            "profile_error": bool(table_profile.get("profiling_error")),
            "business_meaning_validated": False,
        }
        if row_count <= 0:
            rejected.append({
                "table_id": table_id,
                "reason": "empty_table",
                "evidence": evidence,
            })
            continue
        checked.append({
            **candidate,
            "confidence": "low",
            "validation": "live_row_count_checked",
            "business_meaning_validated": False,
            "evidence": evidence,
        })

    result = dict(analysis)
    result["tables"] = checked
    result["rejected_candidates"] = rejected
    result["validation_method"] = "read_only_live_row_count_check_only"
    result["business_meaning_validated"] = False
    if not checked:
        result["role"] = "unknown"
        result["uncertainty"] = (
            "هیچ نامزدی با شمارش زنده فقط‌خواندنی تأیید نشد؛ "
            "معنای تجاری نیز بدون شواهد مستقل قابل تأیید نیست."
        )
    return result
