from app.analysis.business_concepts import discover_business_concepts


def test_business_concept_requires_multiple_independent_evidence_families():
    profile = {
        "tables": [
            {"table_id": "T1", "table": "SalesLedger", "semantic_tokens": ["sales", "ledger"],
             "columns": [{"semantic_roles": ["amount", "date"]}], "relationship_count": 1},
            {"table_id": "T2", "table": "SalesArchive", "semantic_tokens": ["sales"],
             "columns": [], "relationship_count": 0},
        ],
        "table_identity_map": {
            "T1": {"schema": "dbo", "table": "SalesLedger"},
            "T2": {"schema": "dbo", "table": "SalesArchive"},
        },
    }

    result = discover_business_concepts(profile)

    sales = result["concepts"]["sales"]
    assert [item["table_id"] for item in sales] == ["T1"]
    assert sales[0]["validated"] is False
    assert {item["kind"] for item in sales[0]["evidence"]} >= {
        "object_name_tokens", "semantic_column_roles"
    }


def test_header_detail_candidate_requires_catalog_fk_and_semantic_roles():
    profile = {
        "tables": [
            {"table_id": "H", "table": "DocHeader", "semantic_tokens": [],
             "columns": [{"semantic_roles": ["document", "date", "customer"]}],
             "relationship_count": 1},
            {"table_id": "D", "table": "DocLine", "semantic_tokens": [],
             "columns": [{"semantic_roles": ["product", "quantity"]}],
             "relationship_count": 1},
        ],
        "table_identity_map": {
            "H": {"schema": "dbo", "table": "DocHeader"},
            "D": {"schema": "dbo", "table": "DocLine"},
        },
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo", "parent_table": "DocLine",
        "referenced_schema": "dbo", "referenced_table": "DocHeader",
        "foreign_key_name": "FK_DocLine_Header",
    }]}}

    result = discover_business_concepts(profile, snapshot)

    assert len(result["header_detail_candidates"]) == 1
    candidate = result["header_detail_candidates"][0]
    assert candidate["header_table_id"] == "H"
    assert candidate["detail_table_id"] == "D"
    assert candidate["validated"] is False


def test_no_foreign_key_means_no_proven_header_detail_candidate():
    profile = {
        "tables": [
            {"table_id": "H", "columns": [{"semantic_roles": ["document", "date"]}]},
            {"table_id": "D", "columns": [{"semantic_roles": ["product", "quantity"]}]},
        ],
        "table_identity_map": {"H": {"schema": "dbo", "table": "H"},
                               "D": {"schema": "dbo", "table": "D"}},
    }

    assert discover_business_concepts(profile)["header_detail_candidates"] == []


def test_foreign_key_degree_does_not_turn_a_name_match_into_a_business_concept():
    profile = {
        "tables": [{
            "table_id": "T1", "table": "SalesArchive",
            "semantic_tokens": ["sales"], "columns": [],
            "relationship_count": 4,
        }],
        "table_identity_map": {"T1": {"schema": "dbo", "table": "SalesArchive"}},
    }

    assert discover_business_concepts(profile)["concepts"] == {}


def test_candidate_filter_does_not_hide_fk_header_detail_context():
    profile = {
        "tables": [
            {"table_id": "H", "columns": [{"semantic_roles": ["document", "date"]}]},
            {"table_id": "D", "columns": [{"semantic_roles": ["product", "quantity"]}]},
        ],
        "table_identity_map": {"H": {"schema": "dbo", "table": "H"},
                               "D": {"schema": "dbo", "table": "D"}},
    }
    snapshot = {"catalog": {"foreign_keys": [{
        "parent_schema": "dbo", "parent_table": "D",
        "referenced_schema": "dbo", "referenced_table": "H",
        "foreign_key_name": "FK_D_H",
    }]}}

    result = discover_business_concepts(profile, snapshot, candidate_ids={"H"})

    assert result["header_detail_candidates"][0]["detail_table_id"] == "D"



def test_discovers_sales_from_opaque_value_terms_and_transaction_shape():
    profile = {
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "x_1",
            "semantic_tokens": [], "relationship_count": 0,
            "columns": [
                {"column": "A1", "data_type": "datetime2", "semantic_roles": []},
                {"column": "B7", "data_type": "decimal", "semantic_roles": [],
                 "sample_distinct_count": 4, "sample_distinct_ratio": 1.0},
                {"column": "C9", "data_type": "nvarchar", "semantic_roles": [],
                 "sample_value_semantics": {
                     "concepts": ["sales"], "matched_terms": {"sales": ["فروش"]},
                 }},
            ],
        }, {
            "table_id": "T2", "schema": "s", "table": "q_2",
            "semantic_tokens": [], "relationship_count": 0, "columns": [],
        }],
        "table_identity_map": {
            "T1": {"schema": "s", "table": "x_1"},
            "T2": {"schema": "s", "table": "q_2"},
        },
        "data_relationships": {"relationships": [{
            "from_table_id": "T1", "to_table_id": "T2",
            "evidence_type": "sampled_value_overlap", "verified": False,
        }]},
    }

    result = discover_business_concepts(profile)
    sales = result["concepts"]["sales"]

    assert [item["table_id"] for item in sales] == ["T1"]
    kinds = {item["kind"] for item in sales[0]["evidence"]}
    assert "sampled_value_semantics" in kinds
    assert "data_shape_and_relationships" in kinds
    assert sales[0]["validated"] is False


def test_date_numeric_and_relationship_shape_does_not_guess_sales_purchase_or_finance():
    profile = {
        "tables": [{
            "table_id": "T1", "schema": "s", "table": "X123",
            "semantic_tokens": [], "relationship_count": 1,
            "columns": [
                {"column": "A1", "data_type": "datetime2",
                 "semantic_roles": ["date"]},
                {"column": "B7", "data_type": "decimal",
                 "semantic_roles": ["amount"]},
            ],
        }],
        "table_identity_map": {"T1": {"schema": "s", "table": "X123"}},
    }

    result = discover_business_concepts(profile)

    assert result["concepts"] == {}


def test_business_concept_evidence_exposes_flat_hypotheses_for_semantic_consumers():
    profile = {
        "tables": [{
            "table_id": "T1", "schema": "dbo", "table": "SalesRecord",
            "semantic_tokens": ["sales"], "relationship_count": 1,
            "columns": [
                {"column": "Date", "data_type": "datetime2", "semantic_roles": ["date"]},
                {"column": "Amount", "data_type": "decimal", "semantic_roles": ["amount"]},
                {"column": "Customer", "data_type": "int", "semantic_roles": ["customer"]},
                {"column": "Product", "data_type": "int", "semantic_roles": ["product"]},
            ],
        }],
        "table_identity_map": {"T1": {"schema": "dbo", "table": "SalesRecord"}},
    }

    result = discover_business_concepts(profile)

    assert result["hypotheses"]
    assert result["hypotheses"][0]["table_id"] == "T1"
    assert result["hypotheses"][0]["concept"] == "sales"
    assert result["hypotheses"][0] in result["concepts"]["sales"]
