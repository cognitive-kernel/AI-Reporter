"""Read-only live binding checks for visible SQL Server views."""
from __future__ import annotations

import re


_IDENTIFIER = re.compile(r"^[^\x00-\x1f]{1,128}$")


def _quote_identifier(value):
    text = str(value or "")
    if not _IDENTIFIER.fullmatch(text):
        raise ValueError("invalid_sql_module_identifier")
    return "[" + text.replace("]", "]]") + "]"


def validate_view_definitions(connection, snapshot, timeout=5, max_views=50):
    """Compile visible views with SELECT TOP (0); never retrieve business rows."""
    analysis = (snapshot or {}).get("module_analysis") or {}
    modules = analysis.get("modules", []) if isinstance(analysis, dict) else []
    candidates = [
        item for item in modules
        if isinstance(item, dict)
        and "VIEW" in str(item.get("type_desc") or "").upper()
        and item.get("definition_status") == "visible"
        and item.get("parse_status") == "parsed"
    ][:max(1, min(int(max_views), 200))]
    if not candidates:
        return {
            "method": "sqlserver_view_live_binding_v1",
            "checked_count": 0,
            "validated_count": 0,
            "failed_count": 0,
            "results": [],
            "raw_values_disclosed": False,
        }
    had_timeout = hasattr(connection, "timeout")
    results = []
    cursor = None
    original_timeout = getattr(connection, "timeout", None)
    try:
        connection.timeout = max(1, int(timeout))
        cursor = connection.cursor()
        for module in candidates:
            schema = module.get("schema")
            name = module.get("name")
            try:
                sql = (
                    "SELECT TOP (0) * FROM "
                    f"{_quote_identifier(schema)}.{_quote_identifier(name)}"
                )
                cursor.execute(sql)
                results.append({
                    "schema": str(schema)[:128],
                    "name": str(name)[:128],
                    "status": "validated",
                    "method": "read_only_select_top_zero",
                    "rows_retrieved": 0,
                })
            except Exception as exc:
                results.append({
                    "schema": str(schema or "")[:128],
                    "name": str(name or "")[:128],
                    "status": "failed",
                    "method": "read_only_select_top_zero",
                    "error_type": type(exc).__name__,
                    "rows_retrieved": 0,
                })
    except Exception as exc:
        return {
            "method": "sqlserver_view_live_binding_v1",
            "checked_count": 0,
            "validated_count": 0,
            "failed_count": len(candidates),
            "results": [{
                "status": "unavailable",
                "error_type": type(exc).__name__,
                "rows_retrieved": 0,
            }],
            "raw_values_disclosed": False,
        }
    finally:
        if cursor is not None:
            cursor.close()
        if had_timeout:
            connection.timeout = original_timeout

    return {
        "method": "sqlserver_view_live_binding_v1",
        "checked_count": len(results),
        "validated_count": sum(item["status"] == "validated" for item in results),
        "failed_count": sum(item["status"] == "failed" for item in results),
        "results": results,
        "raw_values_disclosed": False,
        "limitations": [
            "TOP (0) validates SQL Server binding and permissions only; it does not prove business meaning or runtime data quality.",
            "Only visible parsed views are checked; procedures, dynamic SQL and hidden definitions are not executed.",
        ],
    }
