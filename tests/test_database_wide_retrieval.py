from app.knowledge.retrieval import SchemaRetriever
from app.services.assistant import DatabaseAssistant


def test_profile_retrieval_uses_persian_business_synonyms_across_all_tables():
    profile = {
        "tables": [
            {
                "table_id": "T00001",
                "schema": "dbo",
                "table": "InventoryBalance",
                "semantic_tokens": ["dbo", "inventorybalance"],
                "relationship_count": 2,
                "columns": [
                    {"column": "QuantityOnHand", "semantic_tokens": ["quantity", "on", "hand"],
                     "data_type": "decimal", "sample_value_kinds": {"numeric": 8}},
                ],
            },
            {
                "table_id": "T00002",
                "schema": "dbo",
                "table": "Product",
                "semantic_tokens": ["dbo", "product"],
                "relationship_count": 1,
                "columns": [
                    {"column": "ProductName", "semantic_tokens": ["product", "name"],
                     "data_type": "nvarchar", "sample_value_kinds": {"text": 8}},
                ],
            },
        ]
    }
    result = DatabaseAssistant._rank_profile_tables(profile, "موجودی پیچ چند تاست؟")
    assert result
    assert result[0]["table"] == "InventoryBalance"
    assert result[0]["columns"][0]["column"] == "QuantityOnHand"


def test_schema_retriever_searches_all_objects_and_matches_persian_synonyms():
    objects = [
        {"schema_name": "dbo", "name": f"Unrelated{i}", "type_desc": "USER_TABLE"}
        for i in range(300)
    ]
    objects.append({"schema_name": "dbo", "name": "InventoryBalance",
                    "type_desc": "USER_TABLE"})
    snapshot = {
        "catalog": {
            "objects": objects,
            "columns": [
                {"schema_name": "dbo", "object_name": "InventoryBalance",
                 "column_name": "QuantityOnHand"},
            ],
            "foreign_keys": [],
        }
    }
    result = SchemaRetriever(max_objects=5).retrieve(snapshot, "موجودی پیچ")
    assert any(item["name"] == "InventoryBalance"
               for item in result["relevant_objects"])
    assert any(item["column_name"] == "QuantityOnHand"
               for item in result["relevant_columns"])
    assert len(result["object_index"]) == 301
