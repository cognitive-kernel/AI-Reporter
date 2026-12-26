def _redact_sql_expression(value):
    """Mask T-SQL string literals without changing identifiers or numeric constants."""
    if not isinstance(value, str) or not value.strip():
        return value

    output = []
    index = 0
    length = len(value)
    while index < length:
        if value.startswith("--", index):
            newline = value.find("\\n", index)
            if newline < 0:
                output.append(value[index:])
                break
            output.append(value[index:newline + 1])
            index = newline + 1
            continue
        if value.startswith("/*", index):
            close = value.find("*/", index + 2)
            if close < 0:
                return "[REDACTED_UNPARSEABLE_SQL_EXPRESSION]"
            output.append(value[index:close + 2])
            index = close + 2
            continue
        if value[index] == "[":
            close = index + 1
            while close < length:
                if value[close] == "]":
                    if close + 1 < length and value[close + 1] == "]":
                        close += 2
                        continue
                    break
                close += 1
            if close >= length:
                return "[REDACTED_UNPARSEABLE_SQL_EXPRESSION]"
            output.append(value[index:close + 1])
            index = close + 1
            continue
        if value[index] == '"':
            close = index + 1
            while close < length:
                if value[close] == '"':
                    if close + 1 < length and value[close + 1] == '"':
                        close += 2
                        continue
                    break
                close += 1
            if close >= length:
                return "[REDACTED_UNPARSEABLE_SQL_EXPRESSION]"
            output.append(value[index:close + 1])
            index = close + 1
            continue
        if value[index] == "'":
            close = index + 1
            while close < length:
                if value[close] == "'":
                    if close + 1 < length and value[close + 1] == "'":
                        close += 2
                        continue
                    break
                close += 1
            if close >= length:
                return "[REDACTED_UNPARSEABLE_SQL_EXPRESSION]"
            output.append("'[REDACTED_STRING_LITERAL]'")
            index = close + 1
            continue
        output.append(value[index])
        index += 1

    return "".join(output)[:2000]


CATALOG_QUERIES = {
"database": "SELECT name, compatibility_level, collation_name, recovery_model_desc, is_read_only FROM sys.databases WHERE database_id=DB_ID()",
"server_info": "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ProductVersion')) AS product_version,CONVERT(nvarchar(128),SERVERPROPERTY('ProductLevel')) AS product_level,CONVERT(nvarchar(128),SERVERPROPERTY('Edition')) AS edition,CONVERT(int,SERVERPROPERTY('EngineEdition')) AS engine_edition,DB_NAME() AS database_name",
"metadata_permissions": "SELECT USER_NAME() AS database_user,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DEFINITION') AS view_definition,HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','VIEW DATABASE STATE') AS view_database_state,HAS_PERMS_BY_NAME(NULL,'SERVER','VIEW ANY DEFINITION') AS view_any_definition",
"schemas": "SELECT s.name,s.schema_id,p.name AS principal_name FROM sys.schemas s LEFT JOIN sys.database_principals p ON p.principal_id=s.principal_id ORDER BY s.name",
"objects": "SELECT s.name AS schema_name,o.name,o.type,o.type_desc,o.create_date,o.modify_date,o.is_ms_shipped FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id ORDER BY s.name,o.name",
"catalog_object_counts": "SELECT s.name AS schema_name,o.type,COUNT_BIG(*) AS object_count FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id GROUP BY s.name,o.type ORDER BY s.name,o.type",
"table_details": "SELECT s.name AS schema_name,t.name AS table_name,t.object_id,t.temporal_type_desc,t.is_memory_optimized,t.durability_desc,t.lock_escalation_desc,t.is_filetable,t.is_external,ds.name AS data_space_name,ps.row_count AS approximate_row_count FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id LEFT JOIN sys.indexes i ON i.object_id=t.object_id AND i.index_id IN (0,1) LEFT JOIN sys.data_spaces ds ON ds.data_space_id=i.data_space_id LEFT JOIN (SELECT object_id,SUM(rows) AS row_count FROM sys.partitions WHERE index_id IN (0,1) GROUP BY object_id) ps ON ps.object_id=t.object_id ORDER BY s.name,t.name",
"view_details": "SELECT s.name AS schema_name,v.name AS table_name,v.object_id,CAST(NULL AS bigint) AS approximate_row_count FROM sys.views v JOIN sys.schemas s ON s.schema_id=v.schema_id WHERE v.is_ms_shipped=0 ORDER BY s.name,v.name",
"change_tracking": "SELECT CHANGE_TRACKING_CURRENT_VERSION() AS current_version,(SELECT COUNT_BIG(*) FROM sys.change_tracking_tables) AS tracked_table_count,(SELECT COUNT_BIG(*) FROM sys.tables WHERE is_ms_shipped=0) AS user_table_count,(SELECT is_auto_cleanup_on FROM sys.change_tracking_databases WHERE database_id=DB_ID()) AS auto_cleanup",
"change_tracking_tables": "SELECT s.name AS schema_name,t.name AS table_name,t.object_id,ct.is_track_columns_updated_on,CHANGE_TRACKING_MIN_VALID_VERSION(t.object_id) AS min_valid_version FROM sys.change_tracking_tables ct JOIN sys.tables t ON t.object_id=ct.object_id JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE t.is_ms_shipped=0 ORDER BY s.name,t.name",
"columns": "SELECT s.name AS schema_name,o.name AS object_name,c.column_id,c.name AS column_name,SCHEMA_NAME(ty.schema_id) AS type_schema,ty.name AS data_type,c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity,c.is_computed FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.columns c ON c.object_id=o.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id WHERE o.is_ms_shipped=0",
"primary_keys": "SELECT s.name AS schema_name,o.name AS table_name,kc.name AS constraint_name,c.name AS column_name,ic.key_ordinal FROM sys.key_constraints kc JOIN sys.objects o ON o.object_id=kc.parent_object_id JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.index_columns ic ON ic.object_id=o.object_id AND ic.index_id=kc.unique_index_id JOIN sys.columns c ON c.object_id=o.object_id AND c.column_id=ic.column_id WHERE kc.type='PK' ORDER BY s.name,o.name,ic.key_ordinal",
"unique_constraints": "SELECT s.name AS schema_name,o.name AS table_name,kc.name AS constraint_name,c.name AS column_name,ic.key_ordinal FROM sys.key_constraints kc JOIN sys.objects o ON o.object_id=kc.parent_object_id JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.index_columns ic ON ic.object_id=o.object_id AND ic.index_id=kc.unique_index_id JOIN sys.columns c ON c.object_id=o.object_id AND c.column_id=ic.column_id WHERE kc.type='UQ' ORDER BY s.name,o.name,ic.key_ordinal",
"check_constraints": "SELECT s.name AS schema_name,o.name AS table_name,cc.name,cc.definition,cc.is_disabled,cc.is_not_trusted FROM sys.check_constraints cc JOIN sys.objects o ON o.object_id=cc.parent_object_id JOIN sys.schemas s ON s.schema_id=o.schema_id ORDER BY s.name,o.name,cc.name",
"default_constraints": "SELECT s.name AS schema_name,o.name AS table_name,c.name AS column_name,dc.name AS constraint_name,dc.definition FROM sys.default_constraints dc JOIN sys.objects o ON o.object_id=dc.parent_object_id JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.columns c ON c.object_id=o.object_id AND c.column_id=dc.parent_column_id ORDER BY s.name,o.name,c.column_id",
"foreign_keys": "SELECT ps.name AS parent_schema,pt.name AS parent_table,pc.name AS parent_column,rs.name AS referenced_schema,rt.name AS referenced_table,rc.name AS referenced_column,fk.name AS foreign_key_name,fkc.constraint_column_id,fk.delete_referential_action_desc,fk.update_referential_action_desc,fk.is_disabled,fk.is_not_trusted FROM sys.foreign_keys fk JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id JOIN sys.tables pt ON pt.object_id=fkc.parent_object_id JOIN sys.schemas ps ON ps.schema_id=pt.schema_id JOIN sys.columns pc ON pc.object_id=pt.object_id AND pc.column_id=fkc.parent_column_id JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id JOIN sys.schemas rs ON rs.schema_id=rt.schema_id JOIN sys.columns rc ON rc.object_id=rt.object_id AND rc.column_id=fkc.referenced_column_id ORDER BY ps.name,pt.name,fk.name,fkc.constraint_column_id",
"indexes": "SELECT s.name AS schema_name,o.name AS table_name,i.name AS index_name,i.type_desc,i.is_unique,i.is_primary_key,i.is_unique_constraint,i.is_disabled,i.fill_factor,i.has_filter,i.filter_definition,i.is_hypothetical,c.name AS column_name,ic.key_ordinal,ic.index_column_id,ic.is_descending_key,ic.is_included_column FROM sys.indexes i JOIN sys.objects o ON o.object_id=i.object_id JOIN sys.schemas s ON s.schema_id=o.schema_id LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE i.index_id>0 ORDER BY s.name,o.name,i.name,ic.key_ordinal,ic.index_column_id",
"modules": "SELECT s.name AS schema_name,o.name,o.type_desc,m.definition,m.uses_ansi_nulls,m.uses_quoted_identifier,m.is_schema_bound FROM sys.sql_modules m JOIN sys.objects o ON o.object_id=m.object_id JOIN sys.schemas s ON s.schema_id=o.schema_id ORDER BY s.name,o.name",
"procedure_result_columns": "SELECT s.name AS schema_name,p.name AS object_name,rs.column_ordinal,rs.name AS column_name,rs.system_type_name AS data_type,rs.is_nullable,rs.error_number FROM sys.procedures p JOIN sys.schemas s ON s.schema_id=p.schema_id CROSS APPLY sys.dm_exec_describe_first_result_set_for_object(p.object_id,0) rs WHERE rs.is_hidden=0 OR rs.error_number IS NOT NULL ORDER BY s.name,p.name,rs.column_ordinal",
"function_signatures": "SELECT s.name AS schema_name,o.name AS object_name,p.parameter_id,p.name AS parameter_name,TYPE_NAME(p.user_type_id) AS data_type,p.max_length,p.precision,p.scale,p.is_output FROM sys.objects o JOIN sys.schemas s ON s.schema_id=o.schema_id JOIN sys.parameters p ON p.object_id=o.object_id WHERE o.type IN ('FN','IF','TF','FS','FT') AND o.is_ms_shipped=0 ORDER BY s.name,o.name,p.parameter_id",
"triggers": "SELECT ps.name AS parent_schema,p.name AS parent_table,o.name AS trigger_name,t.is_disabled,t.is_instead_of_trigger,t.parent_class_desc FROM sys.triggers t JOIN sys.objects o ON o.object_id=t.object_id LEFT JOIN sys.objects p ON p.object_id=t.parent_id LEFT JOIN sys.schemas ps ON ps.schema_id=p.schema_id ORDER BY ps.name,p.name,o.name",
"database_triggers": "SELECT name,is_disabled,is_instead_of_trigger,parent_class_desc FROM sys.triggers WHERE parent_class=0 ORDER BY name",
"synonyms": "SELECT s.name AS schema_name,o.name,sy.base_object_name FROM sys.synonyms sy JOIN sys.objects o ON o.object_id=sy.object_id JOIN sys.schemas s ON s.schema_id=o.schema_id ORDER BY s.name,o.name",
"dependencies": "SELECT OBJECT_SCHEMA_NAME(d.referencing_id) AS referencing_schema,OBJECT_NAME(d.referencing_id) AS referencing_object,ro.type_desc AS referencing_type_desc,d.referenced_server_name,d.referenced_database_name,d.referenced_schema_name,d.referenced_entity_name,d.referenced_id,d.referenced_minor_id,d.is_schema_bound_reference,d.is_ambiguous,d.is_caller_dependent FROM sys.sql_expression_dependencies d LEFT JOIN sys.objects ro ON ro.object_id=d.referencing_id ORDER BY referencing_schema,referencing_object",
"sequences": "SELECT SCHEMA_NAME(schema_id) AS schema_name,name,type_desc,CONVERT(nvarchar(100),start_value) AS start_value,CONVERT(nvarchar(100),increment) AS increment,CONVERT(nvarchar(100),minimum_value) AS minimum_value,CONVERT(nvarchar(100),maximum_value) AS maximum_value,is_cycling,is_cached,CONVERT(nvarchar(100),current_value) AS current_value FROM sys.sequences ORDER BY schema_name,name",
"types": "SELECT SCHEMA_NAME(schema_id) AS schema_name,name,is_user_defined,is_assembly_type,is_table_type FROM sys.types WHERE is_user_defined=1 ORDER BY schema_name,name",
"table_types": "SELECT SCHEMA_NAME(tt.schema_id) AS schema_name,tt.name,tt.type_table_object_id FROM sys.table_types tt ORDER BY schema_name,tt.name",
"xml_schema_collections": "SELECT SCHEMA_NAME(schema_id) AS schema_name,name FROM sys.xml_schema_collections WHERE schema_id<>4 ORDER BY schema_name,name",
"principals": "SELECT name,type_desc,authentication_type_desc,default_schema_name,is_fixed_role FROM sys.database_principals WHERE principal_id>4 ORDER BY name",
"role_memberships": "SELECT rolep.name AS role_name,memberp.name AS member_name FROM sys.database_role_members drm JOIN sys.database_principals rolep ON rolep.principal_id=drm.role_principal_id JOIN sys.database_principals memberp ON memberp.principal_id=drm.member_principal_id ORDER BY rolep.name,memberp.name",
"permissions": "SELECT USER_NAME(grantee_principal_id) AS grantee,permission_name,state_desc,class_desc,OBJECT_SCHEMA_NAME(major_id) AS schema_name,OBJECT_NAME(major_id) AS object_name FROM sys.database_permissions ORDER BY grantee,permission_name",
"extended_properties": "SELECT class,class_desc,major_id,minor_id,OBJECT_SCHEMA_NAME(major_id) AS schema_name,OBJECT_NAME(major_id) AS object_name,name,CONVERT(nvarchar(max),value) AS value FROM sys.extended_properties ORDER BY class,major_id,minor_id",
"external_tables": "SELECT s.name AS schema_name,t.name,et.location,et.data_source_id,et.file_format_id FROM sys.external_tables et JOIN sys.tables t ON t.object_id=et.object_id JOIN sys.schemas s ON s.schema_id=t.schema_id ORDER BY s.name,t.name",
"partition_schemes": "SELECT name,type_desc,function_id,data_space_id FROM sys.partition_schemes ORDER BY name",
"fulltext_indexes": "SELECT OBJECT_SCHEMA_NAME(object_id) AS schema_name,OBJECT_NAME(object_id) AS object_name,unique_index_id,fulltext_catalog_id,is_enabled,change_tracking_state_desc FROM sys.fulltext_indexes ORDER BY schema_name,object_name"
}


def _catalog_summary(objects, table_details):
    type_counts = {}
    for obj in objects:
        # SQL Server exposes sys.objects.type as nchar(2), so values such as
        # "V " and "P " must be normalized before counting.
        type_code = str(obj.get("type") or "").strip() or "UNKNOWN"
        type_desc = str(obj.get("type_desc") or type_code).strip()
        entry = type_counts.setdefault(type_code, {"type_desc": type_desc, "count": 0})
        entry["count"] += 1
    return {
        "object_count": len(objects),
        "object_type_counts": type_counts,
        "user_table_count": len(table_details),
        "view_count": type_counts.get("V", {}).get("count", 0),
        "procedure_count": sum(type_counts.get(code, {}).get("count", 0)
                               for code in ("P", "PC", "X")),
        "function_count": sum(type_counts.get(code, {}).get("count", 0)
                              for code in ("FN", "IF", "TF", "FS", "FT")),
        "trigger_count": sum(type_counts.get(code, {}).get("count", 0)
                             for code in ("TR", "TA"))
    }


def inspect_database(connection):
    result = {"catalog": {}, "unavailable": []}
    cursor = connection.cursor()
    try:
        for area, query in CATALOG_QUERIES.items():
            try:
                cursor.execute(query)
                names = [column[0] for column in cursor.description or []]
                result["catalog"][area] = [
                    dict(zip(names, row, strict=False)) for row in cursor.fetchall()
                ]
            except Exception as exc:
                result["unavailable"].append({
                    "area": area,
                    "error": type(exc).__name__,
                    "message": str(exc)[:1000],
                })
    finally:
        cursor.close()
    objects = result["catalog"].get("objects", [])
    result["catalog_summary"] = _catalog_summary(
        objects, result["catalog"].get("table_details", [])
    )
    from app.analysis.module_analyzer import analyze_module_definitions
    from app.analysis.catalog_reconciliation import reconcile_catalog_object_counts

    result["catalog_reconciliation"] = reconcile_catalog_object_counts(
        objects, result["catalog"].get("catalog_object_counts", [])
    )
    module_rows = result["catalog"].get("modules", [])
    result["module_analysis"] = analyze_module_definitions(
        module_rows,
        result["catalog"].get("dependencies", []),
        result["catalog"].get("foreign_keys", []),
    )
    # Module definitions may contain embedded literals or confidential business
    # logic. Keep only the bounded, redacted AST evidence in the snapshot; never
    # persist the full source text in the local knowledge store or API response.
    for module in module_rows:
        if isinstance(module, dict) and "definition" in module:
            module["definition"] = None
            module["definition_status"] = "analyzed_and_redacted"
    # Constraint and filtered-index expressions can also embed private string
    # literals. Retain their parseable structure for reasoning, but never keep
    # literal text in the persisted catalog snapshot.
    for area, fields in (
        ("check_constraints", ("definition",)),
        ("default_constraints", ("definition",)),
        ("indexes", ("filter_definition",)),
    ):
        for item in result["catalog"].get(area, []):
            if isinstance(item, dict):
                for field in fields:
                    if item.get(field):
                        item[field] = _redact_sql_expression(item[field])
    from app.analysis.coverage_diagnostics import build_coverage_diagnostics

    result["coverage"] = {
        "queried_areas": list(CATALOG_QUERIES),
        **build_coverage_diagnostics(
            result["catalog"], result["unavailable"], result["module_analysis"]
        ),
    }
    return result
