"""Safe local catalog-query execution for model-selected metadata requests."""

from copy import deepcopy


class CatalogQueryError(ValueError):
    """Raised when a catalog request cannot be executed safely."""


COLLECTION_SPECS = {
    "tables": ("table_details", (
        "schema_name", "table_name", "temporal_type_desc", "is_memory_optimized",
        "durability_desc", "lock_escalation_desc", "is_filetable", "is_external",
    )),
    "views": ("view_details", ("schema_name", "table_name", "object_id")),
    "objects": ("objects", (
        "schema_name", "name", "type_desc", "create_date", "modify_date",
    )),
    "columns": ("columns", (
        "schema_name", "object_name", "column_name", "data_type", "max_length",
        "precision", "scale", "is_nullable", "is_identity", "is_computed",
    )),
    "primary_keys": ("primary_keys", (
        "schema_name", "table_name", "constraint_name", "column_name", "key_ordinal",
    )),
    "unique_constraints": ("unique_constraints", (
        "schema_name", "table_name", "constraint_name", "column_name", "key_ordinal",
    )),
    "check_constraints": ("check_constraints", (
        "schema_name", "table_name", "name", "definition", "is_disabled", "is_not_trusted",
    )),
    "default_constraints": ("default_constraints", (
        "schema_name", "table_name", "column_name", "constraint_name", "definition",
    )),
    "foreign_keys": ("foreign_keys", (
        "parent_schema", "parent_table", "parent_column", "referenced_schema",
        "referenced_table", "referenced_column", "foreign_key_name",
        "delete_referential_action_desc", "update_referential_action_desc",
        "is_disabled", "is_not_trusted",
    )),
    "relationships": ("foreign_keys", (
        "parent_schema", "parent_table", "parent_column", "referenced_schema",
        "referenced_table", "referenced_column", "foreign_key_name",
        "delete_referential_action_desc", "update_referential_action_desc",
        "is_disabled", "is_not_trusted",
    )),
    "indexes": ("indexes", (
        "schema_name", "table_name", "index_name", "type_desc", "is_unique",
        "is_primary_key", "is_unique_constraint", "is_disabled", "fill_factor",
        "has_filter", "column_name", "key_ordinal", "is_descending_key",
        "is_included_column",
    )),
    "modules": ("modules", (
        "schema_name", "name", "type_desc", "definition_status",
        "uses_ansi_nulls", "uses_quoted_identifier", "is_schema_bound",
    )),
    "module_analysis": ("modules", (
        "schema", "name", "type_desc", "definition_status", "parse_status",
        "statement_count", "select_count", "join_count", "table_count",
        "column_count", "function_count", "projection_count",
        "join_evidence_count", "dependency_count", "parse_error",
    )),
    "module_projections": ("modules", (
        "schema", "name", "type_desc", "select_id", "alias", "expression",
        "expression_facts", "source_tables", "source_columns", "join_path",
        "lineage_status",
    )),
    "module_joins": ("modules", (
        "schema", "name", "type_desc", "select_id", "join_index", "join_type",
        "target_table", "target_alias", "condition", "equality_pairs",
        "relationship_validated", "cardinality_validated",
    )),
    "module_references": ("modules", (
        "schema", "name", "type_desc", "reference_type", "reference_name",
        "reference_schema", "reference_database", "qualified_name",
    )),
"procedure_result_columns": ("procedure_result_columns", (
        "schema_name", "object_name", "column_ordinal", "column_name",
        "data_type", "is_nullable", "error_number",
    )),
"function_signatures": ("function_signatures", (
        "schema_name", "object_name", "parameter_id", "parameter_name",
        "data_type", "max_length", "precision", "scale", "is_output",
    )),
    "triggers": ("triggers", (
        "parent_schema", "parent_table", "trigger_name", "is_disabled",
        "is_instead_of_trigger", "parent_class_desc",
    )),
    "database_triggers": ("database_triggers", (
        "name", "is_disabled", "is_instead_of_trigger", "parent_class_desc",
    )),
    "schemas": ("schemas", ("name", "schema_id", "principal_name")),
    "synonyms": ("synonyms", ("schema_name", "name", "base_object_name")),
    "dependencies": ("dependencies", (
        "referencing_schema", "referencing_object", "referencing_type_desc",
        "referenced_server_name", "referenced_database_name", "referenced_schema_name",
        "referenced_entity_name", "is_schema_bound_reference", "is_ambiguous",
        "is_caller_dependent",
    )),
    "sequences": ("sequences", (
        "schema_name", "name", "type_desc", "start_value", "increment",
        "minimum_value", "maximum_value", "is_cycling", "is_cached",
    )),
    "types": ("types", ("schema_name", "name", "is_user_defined", "is_assembly_type", "is_table_type")),
    "table_types": ("table_types", ("schema_name", "name")),
    "xml_schema_collections": ("xml_schema_collections", ("schema_name", "name")),
    "principals": ("principals", (
        "name", "type_desc", "authentication_type_desc", "default_schema_name", "is_fixed_role",
    )),
    "role_memberships": ("role_memberships", ("role_name", "member_name")),
    "permissions": ("permissions", (
        "grantee", "permission_name", "state_desc", "class_desc", "schema_name", "object_name",
    )),
    "extended_properties": ("extended_properties", (
        "class_desc", "schema_name", "object_name", "name",
    )),
    "external_tables": ("external_tables", (
        "schema_name", "name", "location", "data_source_id", "file_format_id",
    )),
    "partition_schemes": ("partition_schemes", ("name", "type_desc", "function_id", "data_space_id")),
    "fulltext_indexes": ("fulltext_indexes", (
        "schema_name", "object_name", "unique_index_id", "fulltext_catalog_id",
        "is_enabled", "change_tracking_state_desc",
    )),
    "database": ("database", (
        "name", "compatibility_level", "collation_name", "recovery_model_desc", "is_read_only",
    )),
    "server_info": ("server_info", (
        "product_version", "product_level", "edition", "engine_edition", "database_name",
    )),
    "metadata_permissions": ("metadata_permissions", (
        "database_user", "view_definition", "view_database_state", "view_any_definition",
    )),
}

_FILTER_FIELDS = {
    "schema": (
        "schema_name", "schema", "parent_schema", "referenced_schema",
        "referencing_schema", "reference_schema", "tables", "columns",
        "catalog_dependencies",
    ),
    "name": (
        "name", "table_name", "object_name", "trigger_name", "index_name",
        "constraint_name", "foreign_key_name", "sequence_name", "schema_name",
        "alias", "referencing_object", "reference_name", "tables", "columns",
        "catalog_dependencies",
    ),
    "table": (
        "table_name", "object_name", "parent_table", "referenced_table",
        "target_table", "source_table", "qualified_name", "tables",
    ),
    "column": (
        "column_name", "parent_column", "referenced_column", "column",
        "source_columns", "columns",
    ),
    "type": ("type", "type_desc", "data_type", "referencing_type_desc"),
}


def _restore_filter(value, opaque_catalog):
    if opaque_catalog is None:
        return value
    return opaque_catalog.restore_text(value)


def _flatten_values(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _flatten_values(item)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _flatten_values(item)
    elif value is not None:
        yield str(value).casefold()


def _matches(row, filters, opaque_catalog, searchable_fields=None):
    for key, raw_value in filters.items():
        value = _restore_filter(raw_value, opaque_catalog).casefold()
        if not value:
            continue
        if key == "contains":
            candidates = [
                candidate
                for field in (searchable_fields or tuple(row))
                for candidate in _flatten_values(row.get(field))
            ]
            if not any(value in candidate for candidate in candidates):
                return False
            continue
        fields = _FILTER_FIELDS[key]
        candidates = [
            candidate for field in fields
            for candidate in _flatten_values(row.get(field))
        ]
        if not any(candidate == value for candidate in candidates):
            return False
    return True


def execute_catalog_query(request, snapshot, profile=None, opaque_catalog=None):
    """Execute a bounded query against the persisted snapshot, never against SQL Server."""
    if not isinstance(request, dict):
        raise CatalogQueryError("catalog_request_invalid")
    collection = str(request.get("collection") or "").casefold()
    operation = str(request.get("operation") or "").casefold()
    if collection not in COLLECTION_SPECS:
        raise CatalogQueryError("catalog_collection_not_allowed")
    if operation not in {"count", "list", "describe", "relationships"}:
        raise CatalogQueryError("catalog_operation_not_allowed")
    if operation == "relationships" and collection not in {"relationships", "foreign_keys"}:
        raise CatalogQueryError("relationships_operation_requires_relationship_collection")

    area, fields = COLLECTION_SPECS[collection]
    catalog = (snapshot or {}).get("catalog") or {}
    unavailable = (snapshot or {}).get("unavailable") or []
    unavailable_areas = {
        str(item.get("area") or "").casefold()
        for item in unavailable if isinstance(item, dict)
    }
    if area.casefold() in unavailable_areas:
        return {
            "status": "unavailable",
            "collection": collection,
            "operation": operation,
            "answer": "این بخش از کاتالوگ در زمان اسکن در دسترس نبوده است.",
            "data": {"complete": False, "source": "saved_database_catalog"},
        }

    if collection in {"module_analysis", "module_projections", "module_joins", "module_references"}:
        modules = ((snapshot or {}).get("module_analysis") or {}).get("modules") or []
        source_rows = []
        for module in modules:
            if not isinstance(module, dict):
                continue
            base = {
                "schema": module.get("schema"),
                "name": module.get("name"),
                "type_desc": module.get("type_desc"),
            }
            if collection == "module_analysis":
                source_rows.append({
                    **base,
                    **{key: module.get(key) for key in (
                        "definition_status", "parse_status", "statement_count",
                        "select_count", "join_count", "parse_error",
                    )},
                    "table_count": len(module.get("tables") or []),
                    "column_count": len(module.get("columns") or []),
                    "function_count": len(module.get("functions") or []),
                    "projection_count": len(module.get("projections") or []),
                    "join_evidence_count": len(module.get("join_evidence") or []),
                    "dependency_count": len(module.get("catalog_dependencies") or []),
                })
            elif collection == "module_projections":
                for projection in module.get("projections") or []:
                    if isinstance(projection, dict):
                        source_rows.append({**base, **projection})
            elif collection == "module_joins":
                for join in module.get("join_evidence") or []:
                    if isinstance(join, dict):
                        source_rows.append({**base, **join})
            else:
                for reference_type, field in (
                    ("table", "tables"), ("column", "columns"),
                    ("catalog_dependency", "catalog_dependencies"),
                ):
                    for reference in module.get(field) or []:
                        if not isinstance(reference, dict):
                            continue
                        source_rows.append({
                            **base,
                            "reference_type": reference_type,
                            "reference_name": (
                                reference.get("qualified_name")
                                or reference.get("name")
                                or reference.get("object")
                                or reference.get("column")
                            ),
                            "reference_schema": reference.get("schema"),
                            "reference_database": reference.get("database"),
                            "qualified_name": reference.get("qualified_name"),
                            "column": reference.get("column") or reference.get("name"),
                        })
    else:
        source_rows = catalog.get(area) or []
    if isinstance(source_rows, dict):
        source_rows = [source_rows]
    if not isinstance(source_rows, list):
        source_rows = []
    if collection == "tables" and not source_rows:
        source_rows = [
            {
                "schema_name": item.get("schema_name"),
                "table_name": item.get("name"),
            }
            for item in catalog.get("objects", [])
            if str(item.get("type") or "").strip() == "U"
            or str(item.get("type_desc") or "").strip().upper() == "USER_TABLE"
        ]

    filters = request.get("filters") or {}
    if not isinstance(filters, dict) or set(filters) - set(_FILTER_FIELDS) - {"contains"}:
        raise CatalogQueryError("catalog_filters_invalid")
    matched = [
        row for row in source_rows
        if isinstance(row, dict) and _matches(row, filters, opaque_catalog, fields)
    ]
    total_count = len(matched)
    try:
        limit = min(max(int(request.get("limit", 20)), 1), 100)
    except (TypeError, ValueError):
        limit = 20

    if operation == "count":
        return {
            "status": "completed",
            "collection": collection,
            "operation": operation,
            "answer": f"تعداد موارد مطابق شواهد ذخیره‌شده: {total_count:,}",
            "data": {
                "count": total_count,
                "filters": deepcopy(filters),
                "source": "saved_database_catalog",
                "complete": True,
            },
        }

    selected = matched[:limit]
    rows = [
        {field: row.get(field) for field in fields if field in row}
        for row in selected
    ]
    labels = []
    for row in rows:
        identity = [
            str(row.get(key)) for key in (
                "schema_name", "table_name", "object_name", "column_name",
                "name", "parent_table", "referenced_table", "foreign_key_name",
                "index_name", "trigger_name",
            ) if row.get(key) is not None
        ]
        labels.append(" / ".join(identity) or str(row))
    title = {
        "tables": "جدول‌ها",
        "objects": "آبجکت‌ها",
        "columns": "ستون‌ها",
        "foreign_keys": "روابط کلید خارجی",
        "relationships": "روابط کلید خارجی",
        "primary_keys": "کلیدهای اصلی",
        "unique_constraints": "قیود یکتا",
        "check_constraints": "قیود بررسی",
        "default_constraints": "مقادیر پیش‌فرض",
        "indexes": "ایندکس‌ها",
        "modules": "ماژول‌ها",
        "module_analysis": "تحلیل ساختاری ماژول‌ها",
        "module_projections": "خروجی‌ها و فرمول‌های ماژول‌ها",
        "module_joins": "اتصالات ماژول‌ها",
        "module_references": "ارجاعات ماژول‌ها",
        "triggers": "تریگرها",
        "schemas": "اسکیماها",
        "permissions": "مجوزها",
    }.get(collection, collection)
    answer = f"{len(rows):,} مورد از {total_count:,} مورد «{title}» در ایندکس محلی"
    if labels:
        answer += ":\n" + "\n".join(
            f"{index}. {label}" for index, label in enumerate(labels, start=1)
        )
    return {
        "status": "completed",
        "collection": collection,
        "operation": operation,
        "answer": answer,
        "data": {
            "rows": rows,
            "returned_count": len(rows),
            "total_count": total_count,
            "truncated": total_count > len(rows),
            "limit": limit,
            "filters": deepcopy(filters),
            "source": "saved_database_catalog",
            "complete": True,
        },
    }
