from app.analysis.question_dictionary import (
    DICTIONARY_VERSION,
    build_question_dictionary,
    relevant_dictionary_entries,
)


def test_dictionary_extracts_only_validated_query_references_and_intent_shape():
    entry = build_question_dictionary(
        "How is the operational margin calculated?",
        "SELECT SUM(d.X7) AS total_value FROM dbo.Q9 AS h "
        "JOIN dbo.X123 AS d ON h.K1 = d.K2 GROUP BY h.K3",
        {"intent": "aggregate a financial measure by period",
         "concepts": ["financial measure", "period"]},
        snapshot_id=42,
    )

    assert entry["version"] == DICTIONARY_VERSION
    assert entry["snapshot_id"] == 42
    assert entry["intent"] == "aggregate a financial measure by period"
    assert entry["tables"] == ["dbo.Q9", "dbo.X123"]
    assert "d.X7" in entry["columns"]
    assert "h.K1" in entry["columns"]
    assert entry["operations"]["aggregates"] == ["SUM"]
    assert entry["operations"]["grouped"] is True
    assert entry["operations"]["join_count"] == 1
    assert "parameters" not in entry
    assert "sql" not in entry
    assert "operational margin" not in str(entry)


def test_dictionary_retrieval_uses_current_candidate_table_overlap():
    entries = [
        {"version": DICTIONARY_VERSION, "tables": ["dbo.Q9"],
         "intent": "first mapping"},
        {"version": DICTIONARY_VERSION, "tables": ["dbo.Unrelated"],
         "intent": "unrelated mapping"},
        {"version": "old_version", "tables": ["dbo.Q9"],
         "intent": "stale format"},
    ]

    result = relevant_dictionary_entries(entries, {"dbo.q9"})

    assert [item["intent"] for item in result] == ["first mapping"]


def test_dictionary_does_not_store_raw_question_or_query_parameter_values():
    entry = build_question_dictionary(
        "Show customer data for secret-customer-987",
        "SELECT * FROM dbo.T1 WHERE K1 = 'secret-customer-987'",
        {"intent": "filter records by a supplied identifier"},
    )

    serialized = str(entry)
    assert "secret-customer-987" not in serialized
    assert "SELECT" not in serialized
