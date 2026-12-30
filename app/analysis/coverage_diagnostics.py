"""Explain catalog scan coverage and metadata visibility limitations."""


def build_coverage_diagnostics(catalog, unavailable, module_analysis=None):
    unavailable = list(unavailable or [])
    modules = catalog.get("modules", [])
    objects = catalog.get("objects", [])
    permissions = catalog.get("metadata_permissions", [])
    server_info = catalog.get("server_info", [])
    permission = permissions[0] if permissions else {}
    server = server_info[0] if server_info else {}

    hidden_modules = [
        item for item in modules
        if not item.get("definition") or not str(item.get("definition")).strip()
    ]
    failed_areas = {str(item.get("area")) for item in unavailable}
    limitations = []
    if failed_areas:
        limitations.append({
            "code": "catalog_areas_unavailable",
            "areas": sorted(failed_areas),
            "detail": "One or more catalog queries failed; their results are incomplete.",
        })
    if permission.get("view_definition") in (0, False, None):
        limitations.append({
            "code": "view_definition_not_confirmed",
            "detail": "VIEW DEFINITION permission is absent or could not be confirmed; view/procedure definitions and application rules may be unavailable. A DBA can grant database-scoped VIEW DEFINITION to the existing read-only user.",
        })
    if hidden_modules:
        limitations.append({
            "code": "hidden_or_empty_module_definitions",
            "count": len(hidden_modules),
            "detail": "A NULL or empty module definition can indicate encryption or unavailable metadata; the cause is not inferred.",
        })
    if not server.get("product_version"):
        limitations.append({
            "code": "server_version_unknown",
            "detail": "SQL Server version information could not be retrieved.",
        })
    limitations.extend([
        {
            "code": "database_scope_only",
            "detail": "Server-level objects, SQL Agent jobs, linked-server configuration and external systems are outside this database scan.",
        },
        {
            "code": "metadata_visibility",
            "detail": "Catalog visibility is limited by the connected principal's permissions.",
        },
    ])
    return {
        "server": {
            "product_version": server.get("product_version"),
            "product_level": server.get("product_level"),
            "edition": server.get("edition"),
            "engine_edition": server.get("engine_edition"),
            "database_name": server.get("database_name"),
            "database_user": permission.get("database_user"),
        },
        "permissions": {
            "view_definition": permission.get("view_definition"),
            "view_database_state": permission.get("view_database_state"),
            "view_any_definition": permission.get("view_any_definition"),
        },
        "counts": {
            "catalog_object_count": len(objects),
            "module_count": len(modules),
            "hidden_or_empty_module_definition_count": len(hidden_modules),
            "unavailable_area_count": len(unavailable),
        },
        "unavailable_areas": sorted(failed_areas),
        "limitations": limitations,
        "complete": bool(server) and permission.get("view_definition") == 1 and not failed_areas and not hidden_modules,
    }
