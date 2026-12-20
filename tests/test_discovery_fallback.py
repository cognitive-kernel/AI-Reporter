from app.analysis.discovery_fallback import build_discovery_fallback


def test_fallback_selects_sales_candidates_without_llm_output():
    evidence = {
        "concepts": {
            "sales": [
                {"table_id": "S1", "score": 9, "confidence": "medium",
                 "evidence": [{"kind": "object_name_tokens", "matches": ["invoice"]},
                              {"kind": "semantic_column_roles", "matches": ["amount", "date"]}]}
            ],
            "purchase": [{"table_id": "P1", "score": 12}],
        }
    }

    result = build_discovery_fallback("اسم تیبل فروش رو پیدا کن", evidence)

    assert result["role"] == "sales"
    assert result["tables"][0]["table_id"] == "S1"
    assert result["discovery_source"] == "deterministic_catalog_profile_fallback"


def test_fallback_does_not_invent_candidates_or_claim_confirmation():
    result = build_discovery_fallback("اسم تیبل فروش", {"concepts": {"sales": []}})

    assert result is None


def test_fallback_ignores_unrelated_concepts():
    result = build_discovery_fallback(
        "اسم تیبل فروش", {"concepts": {"purchase": [{"table_id": "P1"}]}}
    )

    assert result is None


def test_fallback_limits_candidates_and_rejects_invalid_limit():
    evidence = {"concepts": {"sales": [
        {"table_id": f"S{i}", "score": i, "confidence": "low"} for i in range(20)
    ]}}

    result = build_discovery_fallback("sales table", evidence, limit=3)

    assert len(result["tables"]) == 3
    try:
        build_discovery_fallback("sales", evidence, limit=0)
    except ValueError:
        pass
    else:
        raise AssertionError("non-positive limit must fail")
