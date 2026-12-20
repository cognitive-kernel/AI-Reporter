from app.analysis.value_semantics import extract_value_semantics


def test_extracts_allowlisted_business_terms_from_opaque_column_values():
    result = extract_value_semantics([
        "فروش نقدی", "فروش اعتباری", "خرید مواد اولیه", "مشتری",
    ])

    assert {"sales", "purchase", "customer"} <= set(result["concepts"])
    assert "فروش" in result["matched_terms"]["sales"]
    assert "خرید" in result["matched_terms"]["purchase"]
    assert "فروش نقدی" not in repr(result)
    assert "مواد اولیه" not in repr(result)


def test_does_not_return_unrecognized_or_personal_text():
    result = extract_value_semantics([
        "Ali Rezaei", "person@example.com", "random free text",
    ])

    assert result["concepts"] == []
    assert result["matched_terms"] == {}



def test_ambiguous_handover_term_can_support_inventory_and_document_roles():
    result = extract_value_semantics(["حواله انبار"])

    assert "inventory" in result["concepts"]
    assert "document" in result["concepts"]
    assert "حواله" in result["matched_terms"]["inventory"]
    assert "حواله" in result["matched_terms"]["document"]
