from app.knowledge.retrieval import SchemaRetriever
from app.services.assistant import DatabaseAssistant


def test_profile_retrieval_uses_structural_evidence_independent_of_question_words():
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


def test_schema_retriever_keeps_full_index_without_keyword_dependent_selection():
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
    assert result["relevant_objects"] == []
    assert result["relevant_columns"] == []
    assert len(result["object_index"]) == 301



def test_question_planner_receives_persian_semantic_discovery_request():
    from app.services.question_planner import build_question_plan_messages

    question = (
        "جدول‌ها و ستون‌های مرتبط با فروش را در دیتابیس "
        "شناسایی کن و روابط مستقیم و غیرمستقیم آن‌ها را توضیح بده."
    )
    messages = build_question_plan_messages(question, {
        "available_catalog_collections": ["tables", "columns", "relationships"],
    })
    assert question in messages[1]["content"]
    assert "Do not classify by fixed keywords" in messages[0]["content"]


def test_question_planner_receives_english_semantic_discovery_request():
    from app.services.question_planner import build_question_plan_messages

    question = "Find the tables related to sales and explain their relationships"
    messages = build_question_plan_messages(question, {
        "available_catalog_collections": ["tables", "columns", "relationships"],
    })
    assert question in messages[1]["content"]
    assert "Do not classify by fixed keywords" in messages[0]["content"]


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


def test_relationship_evidence_finds_indirect_fk_path_and_preserves_direction():
    from app.analysis.relationship_graph import build_relationship_evidence

    snapshot = {"catalog": {"foreign_keys": [
        {"parent_schema": "dbo", "parent_table": "InvoiceLine",
         "referenced_schema": "dbo", "referenced_table": "Invoice",
         "constraint_name": "FK_Line_Invoice", "parent_column": "InvoiceID",
         "referenced_column": "InvoiceID"},
        {"parent_schema": "dbo", "parent_table": "Invoice",
         "referenced_schema": "dbo", "referenced_table": "Customer",
         "constraint_name": "FK_Invoice_Customer", "parent_column": "CustomerID",
         "referenced_column": "CustomerID"},
    ]}}
    ids = {
        ("dbo", "invoiceline"): "T00001",
        ("dbo", "invoice"): "T00002",
        ("dbo", "customer"): "T00003",
    }

    result = build_relationship_evidence(snapshot, ids, {"T00001", "T00003"})
    assert result["direct_relationships"] == [
        {
            "from_table_id": "T00001", "to_table_id": "T00002",
            "direction": "declared_fk",
            "foreign_key": {
                "constraint_name": "FK_Line_Invoice",
                "parent_column": "InvoiceID",
                "referenced_column": "InvoiceID",
            },
        },
        {
            "from_table_id": "T00002", "to_table_id": "T00003",
            "direction": "declared_fk",
            "foreign_key": {
                "constraint_name": "FK_Invoice_Customer",
                "parent_column": "CustomerID",
                "referenced_column": "CustomerID",
            },
        },
    ]
    assert len(result["indirect_paths"]) == 1
    path = result["indirect_paths"][0]
    assert path["table_ids"] == ["T00001", "T00002", "T00003"]
    assert path["hop_count"] == 2
    assert path["evidence_type"] == "foreign_key_path"
    assert path["steps"][1]["declared_from_table_id"] == "T00002"


def test_relationship_evidence_does_not_invent_paths_without_fk_edges():
    from app.analysis.relationship_graph import build_relationship_evidence

    result = build_relationship_evidence(
        {"catalog": {"foreign_keys": []}},
        {("dbo", "a"): "T00001", ("dbo", "b"): "T00002"},
        {"T00001", "T00002"},
    )
    assert result["direct_relationships"] == []
    assert result["indirect_paths"] == []


def test_relationship_evidence_respects_hop_limit_and_path_limit():
    from app.analysis.relationship_graph import build_relationship_evidence

    fks = []
    for left, right in [("A", "B"), ("B", "C"), ("C", "D")]:
        fks.append({
            "parent_schema": "dbo", "parent_table": left,
            "referenced_schema": "dbo", "referenced_table": right,
            "constraint_name": f"FK_{left}_{right}",
        })
    ids = {("dbo", name.casefold()): f"T{i:05d}"
           for i, name in enumerate("ABCD", start=1)}
    limited = build_relationship_evidence(
        {"catalog": {"foreign_keys": fks}}, ids,
        {"T00001", "T00004"}, max_hops=2,
    )
    assert limited["indirect_paths"] == []


def test_discovery_answer_displays_only_catalog_proven_indirect_paths():
    profile = {
        "table_identity_map": {
            "T00001": {"schema": "dbo", "table": "InvoiceLine"},
            "T00002": {"schema": "dbo", "table": "Invoice"},
            "T00003": {"schema": "dbo", "table": "Customer"},
        }
    }
    analysis = {
        "role": "sales",
        "tables": [
            {"table_id": "T00001", "reason": "invoice detail",
             "confidence": "medium", "validation": "live_sql_verified",
             "evidence": {"row_count": 12}},
        ],
        "relationship_evidence": {
            "indirect_paths": [{
                "table_ids": ["T00001", "T00002", "T00003"],
                "hop_count": 2, "evidence_type": "foreign_key_path",
            }],
            "truncated": False,
        },
    }
    answer = DatabaseAssistant._format_discovery_answer(analysis, profile)
    assert "[dbo].[InvoiceLine]" in answer
    assert "[dbo].[Invoice] ← [dbo].[Customer]" in answer
    assert "مدرک: FK" in answer


def test_discovery_prompt_budget_compacts_unconstrained_relationship_evidence():
    import json

    prompt = {
        "question": "جدول فروش",
        "candidates": [
            {"table_id": "T00001", "schema": "dbo", "table": "SalesHeader",
             "columns": [{"column": "SalesID", "data_type": "int"}]},
        ],
        "unconstrained_relationships": [
            {"from_table": {"table": "A" + str(i)},
             "to_table": {"table": "B" + str(i)},
             "evidence": "x" * 500}
            for i in range(500)
        ],
        "relationship_graph": [],
        "indirect_relationship_paths": [],
    }

    serialized = DatabaseAssistant._fit_discovery_prompt(prompt, max_chars=5000)
    parsed = json.loads(serialized)
    assert len(serialized) <= 5000
    assert parsed["candidates"][0]["table_id"] == "T00001"
    assert parsed["candidates"][0]["table"] == "SalesHeader"


def test_profile_retrieval_uses_structural_evidence_when_names_are_opaque():
    profile = {
        "tables": [
            {
                "table_id": "T00001", "schema": "s", "table": "T041",
                "semantic_tokens": [], "relationship_count": 0,
                "columns": [
                    {"column": "A1", "semantic_tokens": [], "data_type": "datetime2",
                     "sample_value_kinds": {"date": 8}},
                    {"column": "B7", "semantic_tokens": [], "data_type": "decimal",
                     "sample_value_kinds": {"numeric": 8}},
                ],
            },
            {
                "table_id": "T00002", "schema": "s", "table": "C019",
                "semantic_tokens": [], "relationship_count": 0,
                "columns": [
                    {"column": "D3", "semantic_tokens": [], "data_type": "int",
                     "sample_value_kinds": {"numeric": 8}},
                ],
            },
        ],
        "data_relationships": {"relationships": [{
            "from_table_id": "T00001", "to_table_id": "T00002",
            "evidence_type": "sampled_value_overlap", "verified": False,
        }]},
    }

    result = DatabaseAssistant._rank_profile_tables(
        profile, "گزارش عملیات ناشناخته", limit=8
    )

    assert result
    assert result[0]["table_id"] == "T00001"
    assert result[0]["retrieval_method"] == "structural_profile_and_relationship_graph"
    assert result[0]["retrieval_evidence"]["sampled_relationships"] == 1


def test_profile_retrieval_does_not_choose_arbitrary_tables_without_evidence():
    profile = {
        "tables": [
            {
                "table_id": f"T{i:05d}", "schema": "s", "table": f"X{i:05d}",
                "semantic_tokens": [], "relationship_count": 0,
                "columns": [
                    {"column": "A1", "semantic_tokens": [], "data_type": "nvarchar",
                     "sample_value_kinds": {"text": 8}},
                ],
            }
            for i in range(20)
        ],
        "data_relationships": {"relationships": []},
    }

    assert DatabaseAssistant._rank_profile_tables(
        profile, "موضوعی که هیچ شاهدی ندارد", limit=8
    ) == []

def test_opaque_financial_measure_candidate_is_ranked_from_numeric_shape_and_links():
    profile = {
        "tables": [
            {
                "table_id": "T00001", "schema": "s", "table": "X123",
                "relationship_count": 2,
                "columns": [
                    {"column": "A1", "data_type": "decimal",
                     "sample_value_kinds": {"numeric": 8}},
                    {"column": "B7", "data_type": "money",
                     "sample_value_kinds": {"numeric": 8}},
                    {"column": "C4", "data_type": "numeric",
                     "sample_value_kinds": {"numeric": 8}},
                ],
            },
            {
                "table_id": "T00002", "schema": "s", "table": "Q9",
                "relationship_count": 0,
                "columns": [
                    {"column": "D3", "data_type": "nvarchar",
                     "sample_value_kinds": {"text": 8}},
                ],
            },
        ],
        "data_relationships": {"relationships": []},
    }

    result = DatabaseAssistant._rank_profile_tables(
        profile, "a completely different wording", limit=8
    )

    assert result
    assert result[0]["table"] == "X123"
    assert result[0]["retrieval_evidence"]["numeric_columns"] == 3
    assert all(item["table"] != "Q9" for item in result)



def test_semantic_retrieval_can_select_a_view_from_its_profiled_data_shape():
    profile = {
        "tables": [],
        "view_profiles": [{
            "table_id": "V00001",
            "object_type": "VIEW",
            "schema": "reporting",
            "table": "opaque_view",
            "sampled_rows": 8,
            "relationship_count": 0,
            "columns": [
                {"column": "c1", "data_type": "decimal",
                 "sample_value_kinds": {"numeric": 8}, "sample_non_null_count": 8},
                {"column": "c2", "data_type": "datetime2",
                 "sample_value_kinds": {"date": 8}, "sample_non_null_count": 8},
            ],
        }],
        "data_relationships": {"relationships": []},
    }

    result = DatabaseAssistant._rank_profile_tables(
        profile, "a natural-language question unrelated to object identifiers", limit=5
    )

    assert result
    assert result[0]["table_id"] == "V00001"
    assert result[0]["object_type"] == "VIEW"
