import pytest

from app.analysis.discovery_fallback import build_discovery_fallback


def test_fallback_does_not_map_question_terms_to_fixed_business_roles():
    evidence = {"concepts": {"sales": [{"table_id": "S1"}]}}

    assert build_discovery_fallback("اسم تیبل فروش رو پیدا کن", evidence) is None
    assert build_discovery_fallback("find sales", evidence) is None


def test_fallback_rejects_invalid_candidate_limit():
    with pytest.raises(ValueError):
        build_discovery_fallback("anything", {}, limit=0)
