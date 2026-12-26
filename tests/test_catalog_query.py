from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.catalog_query import execute_catalog_query


def _snapshot():
    return {
        "catalog": {
            "table_details": [
                {"schema_name": "dbo", "table_name": "Orders"},
                {"schema_name": "sales", "table_name": "Invoices"},
            ],
            "view_details": [{"schema_name": "reporting", "table_name": "v_summary", "object_id": 99}],
            "columns": [
                {"schema_name": "dbo", "object_name": "Orders",
                 "column_name": "OrderId", "data_type": "int"},
                {"schema_name": "sales", "object_name": "Invoices",
                 "column_name": "InvoiceDate", "data_type": "date"},
            ],
            "foreign_keys": [{
                "parent_schema": "sales", "parent_table": "InvoiceItems",
                "parent_column": "InvoiceId", "referenced_schema": "sales",
                "referenced_table": "Invoices", "referenced_column": "Id",
                "foreign_key_name": "FK_InvoiceItems_Invoices",
            }],
        },
        "unavailable": [],
    }


def test_catalog_count_uses_only_saved_snapshot():
    result = execute_catalog_query(
        {"collection": "tables", "operation": "count", "filters": {}, "limit": 20},
        _snapshot(),
    )
    assert result["data"]["count"] == 2
    assert result["data"]["source"] == "saved_database_catalog"


def test_catalog_list_filters_by_schema_and_limits_output():
    snapshot = _snapshot()
    result = execute_catalog_query(
        {
            "collection": "tables", "operation": "list",
            "filters": {"schema": "sales"}, "limit": 1,
        },
        snapshot,
    )
    assert result["data"]["rows"] == [{"schema_name": "sales", "table_name": "Invoices"}]
    assert result["data"]["total_count"] == 1


def test_catalog_filter_restores_opaque_table_names():
    snapshot = _snapshot()
    opaque = OpaqueCatalog(snapshot)
    opaque_table = opaque.anonymize("Orders")
    result = execute_catalog_query(
        {
            "collection": "tables", "operation": "list",
            "filters": {"name": opaque_table}, "limit": 10,
        },
        snapshot,
        opaque_catalog=opaque,
    )
    assert result["data"]["rows"][0]["table_name"] == "Orders"


def test_unavailable_catalog_area_is_not_reported_as_empty():
    snapshot = _snapshot()
    snapshot["unavailable"] = [{"area": "foreign_keys", "error": "PermissionError"}]
    result = execute_catalog_query(
        {"collection": "foreign_keys", "operation": "list", "filters": {}, "limit": 20},
        snapshot,
    )
    assert result["status"] == "unavailable"
    assert result["data"]["complete"] is False



def test_catalog_lists_views_from_the_persisted_inventory():
    result = execute_catalog_query(
        {"collection": "views", "operation": "list",
         "filters": {"schema": "reporting"}, "limit": 10},
        _snapshot(),
    )
    assert result["data"]["rows"] == [
        {"schema_name": "reporting", "table_name": "v_summary", "object_id": 99}
    ]



def test_catalog_lists_stored_procedure_result_columns():
    snapshot = {
        "catalog": {
            "procedure_result_columns": [{
                "schema_name": "dbo", "object_name": "p_summary",
                "column_ordinal": 1, "column_name": "metric",
                "data_type": "decimal(18,2)", "is_nullable": True,
                "error_number": None,
            }],
        },
        "unavailable": [],
    }
    result = execute_catalog_query(
        {"collection": "procedure_result_columns", "operation": "list",
         "filters": {"name": "p_summary"}, "limit": 10},
        snapshot,
    )
    assert result["data"]["rows"][0]["column_name"] == "metric"
    assert result["data"]["rows"][0]["data_type"] == "decimal(18,2)"



def test_catalog_lists_function_signatures_and_return_types():
    snapshot = {
        "catalog": {
            "function_signatures": [{
                "schema_name": "dbo", "object_name": "f_metric",
                "parameter_id": 0, "parameter_name": None,
                "data_type": "decimal", "max_length": 9,
                "precision": 18, "scale": 2, "is_output": False,
            }],
        },
        "unavailable": [],
    }
    result = execute_catalog_query(
        {"collection": "function_signatures", "operation": "list",
         "filters": {"name": "f_metric"}, "limit": 10},
        snapshot,
    )
    assert result["data"]["rows"][0]["parameter_id"] == 0
    assert result["data"]["rows"][0]["data_type"] == "decimal"



def test_catalog_exposes_static_module_projection_and_join_analysis():
    snapshot = {
        "catalog": {},
        "unavailable": [],
        "module_analysis": {
            "modules": [{
                "schema": "dbo",
                "name": "p_report",
                "type_desc": "SQL_STORED_PROCEDURE",
                "definition_status": "visible",
                "parse_status": "parsed",
                "statement_count": 1,
                "select_count": 1,
                "join_count": 1,
                "tables": [{
                    "name": "Orders",
                    "schema": "dbo",
                    "qualified_name": "dbo.Orders",
                }],
                "columns": [{
                    "name": "Amount",
                    "table": "Orders",
                    "schema": "dbo",
                }],
                "projections": [{
                    "select_id": "select:1",
                    "alias": "Total",
                    "expression": "SUM([Amount])",
                    "expression_facts": {
                        "aggregate_functions": ["SUM"],
                        "business_meaning_validated": False,
                    },
                    "source_tables": ["dbo.Orders"],
                    "source_columns": [{
                        "column": "Amount",
                        "source_table": "dbo.Orders",
                        "status": "resolved",
                    }],
                    "join_path": [],
                    "lineage_status": "resolved",
                }],
                "join_evidence": [{
                    "select_id": "select:1",
                    "join_index": 0,
                    "join_type": "INNER",
                    "target_table": "dbo.Customers",
                    "target_alias": "c",
                    "condition": "[o].[CustomerId] = [c].[Id]",
                    "relationship_validated": False,
                    "cardinality_validated": False,
                }],
                "catalog_dependencies": [],
                "parse_error": None,
            }],
        },
    }

    projections = execute_catalog_query(
        {
            "collection": "module_projections",
            "operation": "list",
            "filters": {"schema": "dbo", "column": "Amount"},
            "limit": 10,
        },
        snapshot,
    )
    joins = execute_catalog_query(
        {
            "collection": "module_joins",
            "operation": "list",
            "filters": {"table": "dbo.Customers"},
            "limit": 10,
        },
        snapshot,
    )
    modules = execute_catalog_query(
        {
            "collection": "module_analysis",
            "operation": "describe",
            "filters": {"name": "p_report"},
            "limit": 10,
        },
        snapshot,
    )

    assert projections["data"]["rows"][0]["expression"] == "SUM([Amount])"
    assert projections["data"]["rows"][0]["expression_facts"]["business_meaning_validated"] is False
    assert joins["data"]["rows"][0]["relationship_validated"] is False
    assert modules["data"]["rows"][0]["parse_status"] == "parsed"
