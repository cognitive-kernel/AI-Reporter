from app.analysis.database_inventory import build_database_inventory


def test_database_inventory_covers_object_families_and_scan_limitations():
    snapshot = {
        "catalog": {
            "database": [{"name": "sample"}],
            "server_info": [{"product_version": "16.0"}],
            "schemas": [{"name": "dbo"}],
            "objects": [
                {"type": "U ", "type_desc": "USER_TABLE"},
                {"type": "V ", "type_desc": "VIEW"},
                {"type": "P ", "type_desc": "SQL_STORED_PROCEDURE"},
                {"type": "FN", "type_desc": "SQL_SCALAR_FUNCTION"},
            ],
            "table_details": [{"schema_name": "dbo", "table_name": "opaque"}],
            "columns": [{"column_name": "c1"}],
            "foreign_keys": [{"parent_table": "opaque"}],
            "catalog_object_counts": [{"type": "U", "object_count": 1}],
        },
        "catalog_summary": {
            "view_count": 1, "procedure_count": 1, "function_count": 1,
        },
        "module_analysis": {"summary": {"module_count": 2, "parsed_module_count": 1}},
        "catalog_reconciliation": {"status": "matched"},
        "coverage": {"complete": False, "limitations": [{"code": "metadata_limited"}]},
        "unavailable": [{"area": "permissions", "error": "PermissionError"}],
    }
    profile = {
        "total_table_count": 1,
        "profiled_table_count": 1,
        "failed_table_count": 0,
        "truncated": True,
        "truncation_reasons": ["deep_profile_limit_or_failure"],
        "deep_profile": {"pending_table_count": 1, "truncated": True},
        "view_profiles": [{"table_id": "V00001"}],
        "view_profile_summary": {
            "total_view_count": 2, "profiled_view_count": 1,
            "failed_view_count": 1, "truncated": True,
        },
    }

    result = build_database_inventory(snapshot, profile)

    assert result["database"]["name"] == "sample"
    assert result["object_inventory"]["total_objects"] == 4
    assert result["object_inventory"]["types"] == [
        {"type": "FN", "type_desc": "SQL_SCALAR_FUNCTION", "count": 1},
        {"type": "P", "type_desc": "SQL_STORED_PROCEDURE", "count": 1},
        {"type": "U", "type_desc": "USER_TABLE", "count": 1},
        {"type": "V", "type_desc": "VIEW", "count": 1},
    ]
    assert result["profile_coverage"]["deep_profile"]["pending_table_count"] == 1
    assert result["profile_coverage"]["view_profiles"]["total_views"] == 2
    assert result["profile_coverage"]["view_profiles"]["failed_views"] == 1
    assert result["catalog_coverage"]["complete"] is False
    assert result["catalog_coverage"]["unavailable_areas"] == ["permissions"]
    assert result["raw_database_values_included"] is False
    assert result["business_meaning_inferred_from_names"] is False


def test_database_inventory_handles_empty_or_unavailable_database_snapshot():
    result = build_database_inventory(
        {"catalog": {}, "unavailable": [{"area": "objects"}]}, None
    )
    assert result["object_inventory"]["total_objects"] == 0
    assert result["profile_coverage"]["total_tables"] == 0
    assert result["catalog_coverage"]["complete"] is False
