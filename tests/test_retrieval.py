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

