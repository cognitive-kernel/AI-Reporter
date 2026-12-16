from app.analysis.business_glossary import (
    build_business_glossary,
    expand_business_terms,
)


def test_business_glossary_links_bilingual_terms_to_evidence_and_objects():
    result = build_business_glossary({
        "concepts": {
            "sales": [{
                "table_id": "T0001",
                "schema": "dbo",
                "table": "invoice_header",
                "confidence": "medium",
                "evidence": [
                    {"kind": "object_name_tokens", "matches": ["invoice"]},
                    {"kind": "semantic_column_roles", "matches": ["document", "date"]},
                ],
                "validated": False,
            }],
            "unknown_concept": [{
                "table_id": "T0002", "schema": "dbo", "table": "opaque",
            }],
        }
    })

    assert result["version"] == "1.0"
    assert result["entry_count"] == 1
    assert result["object_count"] == 1
    entry = result["entries"][0]
    assert entry["concept"] == "sales"
    assert "فاکتور" in entry["terms"]["fa"]
    assert "invoice" in entry["terms"]["en"]
    assert entry["objects"][0]["table"] == "invoice_header"
    assert entry["objects"][0]["evidence"][0]["matches"] == ["invoice"]
    assert entry["validated"] is False
    assert result["limitations"]


def test_business_glossary_returns_empty_for_unvalidated_empty_evidence():
    result = build_business_glossary({"concepts": {}})

    assert result["entries"] == []
    assert result["entry_count"] == 0
    assert result["object_count"] == 0


def test_persian_profit_and_loss_expands_to_all_possible_source_domains():
    expanded = expand_business_terms("سود و زیان این دیتابیس را چطور محاسبه کنم؟")

    assert {"سود", "زیان", "درآمد", "هزینه", "فروش", "خرید", "انبار"} <= expanded
    assert {"revenue", "expense", "cost", "sales", "purchase", "inventory"} <= expanded


def test_english_profit_and_loss_expands_to_all_possible_source_domains():
    expanded = expand_business_terms("How do I calculate profit and loss?")

    assert {"profit", "loss", "revenue", "income", "expense", "cost"} <= expanded
    assert {"sales", "purchase", "inventory", "finance", "ledger"} <= expanded


def test_profit_loss_query_expansion_does_not_create_database_object_hypotheses():
    result = build_business_glossary({"concepts": {}})

    assert result["entries"] == []
