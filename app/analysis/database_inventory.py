"""Build a domain-neutral inventory of every scanned SQL Server object.

The inventory is metadata-only: it never reads cell values and never assigns
business meaning from object names.
"""
from collections import Counter


def _count_by_type(objects):
    counts = Counter()
    descriptions = {}
    for item in objects or []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("type") or "").strip().upper() or "UNKNOWN"
        description = str(item.get("type_desc") or code).strip()
        counts[code] += 1
        descriptions[code] = description
    return [
        {"type": code, "type_desc": descriptions[code], "count": count}
        for code, count in sorted(counts.items())
    ]


def _first_row(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0]
    return {}


def build_database_inventory(snapshot, profile=None):
    """Summarize scan coverage and SQL Server object families for model planning."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    catalog = snapshot.get("catalog") or {}
    summary = snapshot.get("catalog_summary") or {}
    coverage = snapshot.get("coverage") or {}
    module_analysis = snapshot.get("module_analysis") or {}
    module_summary = module_analysis.get("summary") or {}
    profile = profile if isinstance(profile, dict) else {}
    unavailable = snapshot.get("unavailable") or []

    object_types = _count_by_type(catalog.get("objects"))
    schemas = catalog.get("schemas") or []
    tables = catalog.get("table_details") or []
    columns = catalog.get("columns") or []
    relationships = catalog.get("foreign_keys") or []

    table_count = int(profile.get("total_table_count") or len(tables))
    profiled_count = int(profile.get("profiled_table_count") or 0)
    deep = profile.get("deep_profile") or {}
    view_summary = profile.get("view_profile_summary") or {}
    return {
        "database": {
            "name": _first_row(catalog.get("database")).get("name"),
            "server_version": _first_row(catalog.get("server_info")).get("product_version"),
        },
        "object_inventory": {
            "total_objects": len(catalog.get("objects") or []),
            "schemas": len(schemas),
            "tables": len(tables),
            "views": int(summary.get("view_count") or 0),
            "procedures": int(summary.get("procedure_count") or 0),
            "functions": int(summary.get("function_count") or 0),
            "triggers": int(summary.get("trigger_count") or 0),
            "columns": len(columns),
            "procedure_result_columns": len(catalog.get("procedure_result_columns") or []),
            "function_signature_rows": len(catalog.get("function_signatures") or []),
            "procedures_with_unresolved_result_metadata": sum(
                1 for item in (catalog.get("procedure_result_columns") or [])
                if isinstance(item, dict) and item.get("error_number") is not None
            ),
            "declared_foreign_key_columns": len(relationships),
            "types": object_types,
            "catalog_object_counts": catalog.get("catalog_object_counts") or [],
            "module_analysis": {
                key: module_summary.get(key)
                for key in (
                    "module_count", "parsed_module_count", "failed_module_count",
                    "projection_count", "dependency_count",
                )
                if module_summary.get(key) is not None
            },
        },
        "profile_coverage": {
            "total_tables": table_count,
            "profiled_tables": profiled_count,
            "failed_tables": int(profile.get("failed_table_count") or 0),
            "truncated": bool(profile.get("truncated")),
            "truncation_reasons": list(profile.get("truncation_reasons") or []),
            "view_profiles": {
                "total_views": int(
                    view_summary.get("total_view_count")
                    or summary.get("view_count")
                    or len(profile.get("view_profiles") or [])
                ),
                "profiled_views": int(view_summary.get("profiled_view_count") or 0),
                "failed_views": int(view_summary.get("failed_view_count") or 0),
                "complete": (
                    not bool(view_summary.get("truncated"))
                    and int(view_summary.get("failed_view_count") or 0) == 0
                    and int(view_summary.get("profiled_view_count") or 0)
                    == int(view_summary.get("total_view_count") or 0)
                    and not any(
                        isinstance(item, dict) and item.get("area") == "view_details"
                        for item in unavailable
                    )
                ),
                "truncated": bool(view_summary.get("truncated")),
                "truncation_reasons": list(view_summary.get("truncation_reasons") or []),
            },
            "deep_profile": {
                key: deep.get(key)
                for key in (
                    "candidate_table_count", "attempted_table_count",
                    "completed_table_count", "pending_table_count",
                    "failed_table_count", "truncated",
                )
                if key in deep
            },
        },
        "catalog_coverage": {
            "complete": bool(coverage.get("complete", False)),
            "unavailable_areas": [
                str(item.get("area")) for item in unavailable
                if isinstance(item, dict) and item.get("area")
            ],
            "limitations": list(coverage.get("limitations") or [])[:50],
            "reconciliation": snapshot.get("catalog_reconciliation") or {},
        },
        "raw_database_values_included": False,
        "business_meaning_inferred_from_names": False,
    }
