from app.analysis.value_semantics import extract_value_semantics


def test_profiles_value_patterns_without_a_business_vocabulary():
    result = extract_value_semantics([
        "2026-01-02", "17.25", "plain category", "plain category", None,
    ])

    assert result["concepts"] == []
    assert result["matched_terms"] == {}
    assert result["value_shape"]["pattern_counts"] == {
        "date_like": 1, "null": 1, "numeric_like": 1, "text": 2,
    }
    assert result["value_shape"]["distinct_count"] == 3
    assert result["raw_values_disclosed"] is False
    assert "plain category" not in repr(result)


def test_personal_or_unrecognized_values_are_not_returned():
    result = extract_value_semantics([
        "Ali Rezaei", "person@example.com", "+1 555 123 4567",
    ])

    assert result["concepts"] == []
    assert result["matched_terms"] == {}
    assert "Ali Rezaei" not in repr(result)
    assert "person@example.com" not in repr(result)
    assert "+1 555 123 4567" not in repr(result)
