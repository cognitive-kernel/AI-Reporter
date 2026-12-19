from app.analysis.business_rule_discovery import discover_business_rule_candidates


def _snapshot():
    return {
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
            ],
        },
        "module_analysis": {
            "modules": [{
                "schema": "dbo",
                "name": "vw_OrderLineTotals",
                "type_desc": "VIEW",
                "parse_status": "parsed",
                "tables": [{"schema": "dbo", "name": "OrderLine", "database": ""}],
                "projections": [{
                    "alias": "LineTotal",
                    "expression": "[UnitPrice] * [Quantity]",
                    "expression_facts": {
                        "referenced_columns": ["Quantity", "UnitPrice"],
                        "arithmetic_operators": ["multiply"],
                        "aggregate_functions": [],
                        "functions": [],
                        "contains_case_expression": False,
                        "contains_cast": False,
                        "formula_candidate": True,
                    },
                }],
            }],
        },
    }


def _profile():
    return {
        "tables": [{
            "schema": "dbo",
            "table": "OrderLine",
            "profiling_error": False,
            "columns": [
                {"column": "UnitPrice", "data_type": "decimal",
                 "semantic_roles": ["amount"], "sample_non_null_count": 10,
                 "sample_distinct_count": 8, "sample_value_kinds": {"numeric": 10}},
                {"column": "Quantity", "data_type": "int",
                 "semantic_roles": ["quantity"], "sample_non_null_count": 10,
                 "sample_distinct_count": 5, "sample_value_kinds": {"numeric": 10}},
            ],
        }],
    }


def test_discovers_candidate_only_when_ast_catalog_and_profile_agree():
    candidates = discover_business_rule_candidates(_snapshot(), _profile())

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["candidate_name"] == "vw_OrderLineTotals_LineTotal"
    assert candidate["definition"]["scope"] == {
        "schema": "dbo", "table": "OrderLine",
    }
    assert candidate["definition"]["measure"]["op"] == "multiply"
    assert candidate["evidence"]["sources"] == [
        "visible_sql_module_ast",
        "current_sqlserver_catalog",
        "current_data_profile",
    ]
    assert candidate["evidence"]["business_meaning_validated"] is False


def test_does_not_discover_candidate_without_profile_evidence():
    profile = _profile()
    profile["tables"][0]["columns"][0]["sample_non_null_count"] = 0

    assert discover_business_rule_candidates(_snapshot(), profile) == []


def test_does_not_discover_aggregate_or_function_expression_as_row_formula():
    snapshot = _snapshot()
    facts = snapshot["module_analysis"]["modules"][0]["projections"][0]["expression_facts"]
    facts["aggregate_functions"] = ["SUM"]

    assert discover_business_rule_candidates(snapshot, _profile()) == []
