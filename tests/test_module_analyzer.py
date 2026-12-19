from app.analysis.module_analyzer import analyze_module_definitions


def test_analyzer_extracts_tables_columns_joins_functions_and_catalog_dependencies():
    modules = [{
        "schema_name": "reporting",
        "name": "vw_sales",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW reporting.vw_sales AS
            SELECT c.CustomerName, SUM(i.TotalAmount) AS TotalSales
            FROM dbo.Invoice AS i
            INNER JOIN dbo.Customer AS c ON c.CustomerID = i.CustomerID
            GROUP BY c.CustomerName
        """,
    }]
    dependencies = [{
        "referencing_schema": "reporting",
        "referencing_object": "vw_sales",
        "referenced_schema_name": "dbo",
        "referenced_entity_name": "Invoice",
        "referenced_database_name": None,
        "referenced_server_name": None,
        "is_ambiguous": False,
        "is_caller_dependent": False,
        "is_schema_bound_reference": False,
    }]

    result = analyze_module_definitions(modules, dependencies)
    module = result["modules"][0]

    assert module["parse_status"] == "parsed"
    total_sales = next(
        item for item in module["projections"] if item["alias"] == "TotalSales"
    )
    assert total_sales["expression_facts"]["referenced_columns"] == ["TotalAmount"]
    assert total_sales["expression_facts"]["aggregate_functions"] == ["SUM"]
    assert total_sales["expression_facts"]["formula_candidate"] is True
    assert total_sales["expression_facts"]["business_meaning_validated"] is False
    assert {item["name"] for item in module["tables"]} == {"Invoice", "Customer"}
    assert {item["name"] for item in module["columns"]} >= {
        "CustomerName", "TotalAmount", "CustomerID"
    }
    assert module["join_count"] == 1
    assert "SUM" in module["functions"]
    assert module["catalog_dependencies"][0]["object"] == "Invoice"
    assert result["summary"]["parsed_module_count"] == 1


def test_analyzer_reports_hidden_definitions_without_inventing_references():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "encrypted_proc",
        "type_desc": "SQL_STORED_PROCEDURE",
        "definition": None,
    }])

    module = result["modules"][0]
    assert module["definition_status"] == "hidden_or_empty"
    assert module["parse_status"] == "not_attempted"
    assert module["tables"] == []
    assert result["summary"]["hidden_or_empty_definition_count"] == 1


def test_analyzer_keeps_catalog_dependencies_separate_from_ast_references():
    result = analyze_module_definitions(
        [{
            "schema_name": "dbo",
            "name": "p_report",
            "type_desc": "SQL_STORED_PROCEDURE",
            "definition": "CREATE PROCEDURE dbo.p_report AS SELECT 1 AS value",
        }],
        [{
            "referencing_schema": "dbo",
            "referencing_object": "p_report",
            "referenced_schema_name": "dbo",
            "referenced_entity_name": "RuntimeOnlyObject",
            "referenced_database_name": None,
            "referenced_server_name": None,
            "is_ambiguous": False,
            "is_caller_dependent": True,
            "is_schema_bound_reference": False,
        }],
    )

    module = result["modules"][0]
    assert module["parse_status"] == "parsed"
    assert module["tables"] == []
    assert module["catalog_dependencies"][0]["object"] == "RuntimeOnlyObject"
    assert module["catalog_dependencies"][0]["is_caller_dependent"] is True

def test_analyzer_redacts_string_literals_from_projection_evidence():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_private_filter",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_private_filter AS
            SELECT
                CASE WHEN status_code = 'CONFIDENTIAL-STATUS'
                     THEN amount * 100 ELSE 0 END AS calculated_amount
            FROM dbo.transactions
        """,
    }])

    module = result["modules"][0]
    expression = module["projections"][0]["expression"]

    assert "CONFIDENTIAL-STATUS" not in expression
    assert "[REDACTED_STRING_LITERAL]" in expression
    assert "* 100" in expression
    assert module["parse_status"] == "parsed"

def test_analyzer_parse_failure_does_not_expose_source_fragments():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "broken_view",
        "type_desc": "VIEW",
        "definition": "CREATE VIEW dbo.broken_view AS SELECT 'PRIVATE-TOKEN' FROM",
    }])

    module = result["modules"][0]
    assert module["parse_status"] == "failed"
    assert module["parse_error"] == "ParseError"
    assert "PRIVATE-TOKEN" not in str(module)




def test_analyzer_extracts_arithmetic_and_case_structure_without_claiming_semantics():
    result = analyze_module_definitions([{
        "schema_name": "dbo",
        "name": "vw_calculation",
        "type_desc": "VIEW",
        "definition": """
            CREATE VIEW dbo.vw_calculation AS
            SELECT
                CASE WHEN quantity > 0
                     THEN quantity * unit_price - discount
                     ELSE 0 END AS net_value
            FROM dbo.detail
        """,
    }])

    facts = result["modules"][0]["projections"][0]["expression_facts"]
    assert facts["referenced_columns"] == ["discount", "quantity", "unit_price"]
    assert facts["arithmetic_operators"] == ["subtract", "multiply"]
    assert facts["contains_case_expression"] is True
    assert facts["formula_candidate"] is True
    assert facts["business_meaning_validated"] is False
