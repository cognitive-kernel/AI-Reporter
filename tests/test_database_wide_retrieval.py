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



def test_table_discovery_recognizes_persian_imperative_sales_request():
    question = (
        "جدول‌ها و ستون‌های مرتبط با فروش را در دیتابیس "
        "شناسایی کن و روابط مستقیم و غیرمستقیم آن‌ها را توضیح بده."
    )
    assert DatabaseAssistant._asks_table_discovery(question) is True


def test_table_discovery_recognizes_english_domain_requests():
    assert DatabaseAssistant._asks_table_discovery(
        "Find the tables related to sales and explain their relationships"
    ) is True


def test_discovery_prompt_budget_keeps_valid_json_and_table_identity():
    import json

    prompt = {
        "question": "sales",
        "candidates": [
            {
                "table_id": f"T{i:05d}",
                "schema": "dbo",
                "table": f"SalesTable{i}",
                "columns": [
                    {"column": f"Column{j}", "semantic_tokens": ["column"],
                     "description": "x" * 100}
                    for j in range(60)
                ],
            }
            for i in range(50)
        ],
        "relationship_graph": [
            {"from_table_id": f"T{i:05d}", "to_table_id": f"T{i+1:05d}",
             "foreign_key": {"constraint_name": "FK_" + "x" * 100}}
            for i in range(100)
        ],
    }
    serialized = DatabaseAssistant._fit_discovery_prompt(prompt, max_chars=12000)
    parsed = json.loads(serialized)
    assert len(serialized) <= 12000
    assert parsed["candidates"]
    assert parsed["candidates"][0]["table_id"] == "T00000"



def test_discovery_prompt_budget_reduces_candidate_count_after_column_compaction():
    import json

    prompt = {
        "question": "sales",
        "candidates": [
            {"table_id": f"T{i:05d}", "schema": "dbo", "table": f"Table{i}",
             "columns": [{"column": f"C{j}"} for j in range(8)]}
            for i in range(100)
        ],
        "relationship_graph": [],
    }
    serialized = DatabaseAssistant._fit_discovery_prompt(prompt, max_chars=5000)
    parsed = json.loads(serialized)
    assert len(serialized) <= 5000
    assert 0 < len(parsed["candidates"]) < 100
