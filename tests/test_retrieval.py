import json

from app.knowledge.retrieval import SchemaRetriever


def test_retrieves_matching_table_columns_and_relationships():
    snapshot = {"catalog": {
        "objects": [
            {"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"},
            {"schema_name": "dbo", "name": "Customers", "type_desc": "USER_TABLE"}
        ],
        "columns": [
            {"schema_name": "dbo", "object_name": "Orders", "column_name": "OrderDate"},
            {"schema_name": "dbo", "object_name": "Customers", "column_name": "CustomerName"}
        ],
        "foreign_keys": [
            {"parent_schema": "dbo", "parent_table": "Orders",
             "referenced_schema": "dbo", "referenced_table": "Customers"}
        ]
    }}
    result = SchemaRetriever().retrieve(snapshot, "Orders OrderDate")
    assert [row["name"] for row in result["relevant_objects"]] == ["Orders"]
    assert result["relevant_columns"][0]["column_name"] == "OrderDate"
    assert len(result["foreign_keys"]) == 1


def test_redacts_string_literals_in_procedure_definitions():
    snapshot = {"catalog": {
        "objects": [{"schema_name": "dbo", "name": "Report", "type_desc": "SQL_STORED_PROCEDURE"}],
        "columns": [],
        "modules": [{"schema_name": "dbo", "name": "Report",
                     "definition": "SELECT 'private-secret' AS token"}]
    }}
    result = SchemaRetriever().retrieve(snapshot, "Report")
    assert "private-secret" not in result["modules"][0]["definition"]
    assert "[redacted]" in result["modules"][0]["definition"]


def test_empty_catalog_returns_empty_context():
    assert SchemaRetriever().retrieve({"catalog": {}}, "any question") == {
        "object_index": [], "relevant_objects": [], "relevant_columns": []
    }


def test_prompt_context_is_valid_json_and_respects_limit():
    result = SchemaRetriever.to_prompt_json({"object_index": [{"name": "A"}] * 100}, max_chars=50)
    assert len(result) <= 50
    assert isinstance(json.loads(result), dict)



def test_opaque_catalog_does_not_fall_back_to_arbitrary_first_tables():
    snapshot = {"catalog": {
        "objects": [
            {"schema_name": "dbo", "name": "T041", "type_desc": "USER_TABLE"},
            {"schema_name": "dbo", "name": "C019", "type_desc": "USER_TABLE"},
        ],
        "columns": [
            {"schema_name": "dbo", "object_name": "T041", "column_name": "A1"},
            {"schema_name": "dbo", "object_name": "C019", "column_name": "B7"},
        ],
    }}

    result = SchemaRetriever().retrieve(snapshot, "سؤال نامرتبط درباره یک موضوع ناشناخته")

    assert result["relevant_objects"] == []
    assert result["relevant_columns"] == []


def test_prompt_defaults_are_bounded_for_local_eight_billion_model():
    result = SchemaRetriever.to_prompt_json({
        "object_index": [{"name": f"T{i}"} for i in range(500)],
        "relevant_objects": [{"name": f"T{i}"} for i in range(30)],
        "relevant_columns": [{"column_name": f"C{i}"} for i in range(1000)],
    })

    payload = json.loads(result)
    assert len(result) <= 16000
    assert len(payload["object_index"]) <= 40
    assert len(payload["relevant_objects"]) <= 8
    assert len(payload["relevant_columns"]) <= 100


def test_prompt_budget_preserves_relevant_static_module_formula_evidence():
    result = SchemaRetriever.to_prompt_json({
        "relevant_objects": [{"name": "X123"}],
        "static_sql_module_evidence": {
            "module_count": 1,
            "modules": [{
                "name": "vw_metric",
                "projections": [{
                    "alias": "metric_total",
                    "expression": "SUM(X123.A1 - X123.B7)",
                    "expression_facts": {"arithmetic_operators": ["subtract"]},
                }],
            }],
            "limitations": ["static only"],
        },
    })

    payload = json.loads(result)
    module = payload["static_sql_module_evidence"]["modules"][0]
    assert module["name"] == "vw_metric"
    assert module["projections"][0]["alias"] == "metric_total"
    assert module["projections"][0]["expression_facts"]["arithmetic_operators"] == [
        "subtract"
    ]


def test_prompt_budget_compacts_static_module_evidence_without_dropping_all_context():
    result = SchemaRetriever.to_prompt_json({
        "relevant_objects": [{"name": "X123"}],
        "static_sql_module_evidence": {
            "module_count": 8,
            "modules": [{
                "name": f"vw_{index}",
                "projections": [
                    {"alias": f"metric_{projection}", "expression": "X" * 800}
                    for projection in range(20)
                ],
                "columns": [{"name": f"C{column}"} for column in range(40)],
            } for index in range(8)],
            "limitations": ["static only"],
        },
    }, max_chars=5000)

    payload = json.loads(result)
    assert len(result) <= 5000
    assert payload["relevant_objects"]
    assert payload["static_sql_module_evidence"]["modules"]


def test_prompt_budget_also_compacts_attached_data_profile():
    result = SchemaRetriever.to_prompt_json({
        "relevant_objects": [{"name": "T"}],
        "database_wide_data_profile": [
            {"table": f"T{i}", "columns": [{"column": f"C{j}", "shape": "x" * 100}
                                             for j in range(50)]}
            for i in range(30)
        ],
    }, max_chars=5000)

    payload = json.loads(result)
    assert len(result) <= 5000
    assert payload["relevant_objects"]
    assert len(payload["database_wide_data_profile"]) < 30



def test_schema_retriever_does_not_depend_on_static_profit_loss_synonyms():
    snapshot = {"catalog": {
        "objects": [{
            "schema_name": "dbo", "name": "X123", "type_desc": "USER_TABLE",
        }],
        "columns": [
            {"schema_name": "dbo", "object_name": "X123",
             "column_name": "NetRevenue"},
            {"schema_name": "dbo", "object_name": "X123",
             "column_name": "CostOfGoodsSold"},
            {"schema_name": "dbo", "object_name": "X123",
             "column_name": "OperatingExpense"},
        ],
    }}

    result = SchemaRetriever().retrieve(snapshot, "سود و زیان را چطور محاسبه کنم؟")

    assert result["relevant_objects"] == []
    assert result["relevant_columns"] == []
    assert result["object_index"][0]["name"] == "X123"
