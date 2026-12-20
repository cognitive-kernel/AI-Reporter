from app.analysis.business_glossary import build_business_glossary


def test_glossary_uses_only_terms_explicitly_supplied_by_database_analysis():
    result = build_business_glossary({
        "concepts": {
            "concept_from_current_database": [{
                "table_id": "T1",
                "schema": "s",
                "table": "X_001",
                "confidence": "low",
                "terms": {"fa": ["اصطلاح مشاهده‌شده"], "en": ["observed term"]},
                "evidence": [{"kind": "database_profile_evidence"}],
            }],
        }
    })

    assert result["version"] == "2.0"
    assert result["entry_count"] == 1
    entry = result["entries"][0]
    assert entry["terms"]["fa"] == ["اصطلاح مشاهده‌شده"]
    assert entry["terms"]["en"] == ["observed term"]
    assert entry["objects"][0]["table_id"] == "T1"
    assert entry["validated"] is False


def test_glossary_does_not_invent_translations_for_predefined_concepts():
    result = build_business_glossary({
        "concepts": {
            "sales": [{
                "table_id": "T1", "schema": "s", "table": "X_001",
                "evidence": [],
            }],
        }
    })

    assert result["entries"] == []
    assert result["entry_count"] == 0


def test_glossary_returns_empty_for_no_database_concept_evidence():
    result = build_business_glossary({"concepts": {}})

    assert result["entries"] == []
    assert result["entry_count"] == 0
    assert result["object_count"] == 0
