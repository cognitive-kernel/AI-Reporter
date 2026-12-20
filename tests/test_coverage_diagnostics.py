from app.analysis.coverage_diagnostics import build_coverage_diagnostics


def test_reports_unavailable_catalog_areas_and_permission_visibility():
    result = build_coverage_diagnostics(
        catalog={
            "objects": [{"name": "T"}],
            "modules": [{"name": "EncryptedProc", "definition": None}],
            "metadata_permissions": [{
                "database_user": "report_reader",
                "view_definition": 0,
                "view_database_state": 0,
                "view_any_definition": None,
            }],
            "server_info": [{
                "product_version": "16.0.1000.6",
                "product_level": "RTM",
                "edition": "Developer Edition",
                "engine_edition": 3,
                "database_name": "Reporting",
            }],
        },
        unavailable=[{"area": "sequences", "error": "PermissionError"}],
    )

    assert result["server"]["product_version"] == "16.0.1000.6"
    assert result["server"]["database_name"] == "Reporting"
    assert result["permissions"]["view_definition"] == 0
    assert result["counts"]["hidden_or_empty_module_definition_count"] == 1
    assert result["unavailable_areas"] == ["sequences"]
    codes = {item["code"] for item in result["limitations"]}
    assert {
        "catalog_areas_unavailable",
        "view_definition_not_confirmed",
        "hidden_or_empty_module_definitions",
        "database_scope_only",
    } <= codes
    assert result["complete"] is False


def test_reports_when_server_and_permission_metadata_are_unavailable():
    result = build_coverage_diagnostics(
        catalog={"objects": [], "modules": []},
        unavailable=[
            {"area": "server_info", "error": "OperationalError"},
            {"area": "metadata_permissions", "error": "OperationalError"},
        ],
    )

    codes = {item["code"] for item in result["limitations"]}
    assert "server_version_unknown" in codes
    assert "view_definition_not_confirmed" in codes
    assert result["server"]["product_version"] is None
