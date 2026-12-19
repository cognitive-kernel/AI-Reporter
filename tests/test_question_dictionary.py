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
    assert "dbo.X123.X7" in entry["columns"]
    assert "dbo.Q9.K1" in entry["columns"]
    assert entry["operations"]["aggregates"] == ["SUM"]
    assert entry["operations"]["grouped"] is True
    assert entry["operations"]["join_count"] == 1
    assert "parameters" not in entry
    assert "sql" not in entry
    assert "operational margin" not in str(entry)


def test_dictionary_retrieval_prioritizes_overlap_then_keeps_recent_semantic_hints():
    entries = [
        {"version": DICTIONARY_VERSION, "tables": ["dbo.Q9"],
         "intent": "first mapping"},
        {"version": DICTIONARY_VERSION, "tables": ["dbo.Unrelated"],
         "intent": "unrelated mapping"},
        {"version": "old_version", "tables": ["dbo.Q9"],
         "intent": "stale format"},
    ]

    result = relevant_dictionary_entries(entries, {"dbo.q9"})

    assert [item["intent"] for item in result] == [
        "first mapping", "unrelated mapping"
    ]


def test_dictionary_does_not_store_raw_question_or_query_parameter_values():
    entry = build_question_dictionary(
        "Show customer data for secret-customer-987",
        "SELECT * FROM dbo.T1 WHERE K1 = 'secret-customer-987'",
        {"intent": "filter records by a supplied identifier"},
    )

    serialized = str(entry)
    assert "secret-customer-987" not in serialized
    assert "SELECT" not in serialized

def test_discovery_dictionary_keeps_only_live_validated_objects():
    from app.analysis.question_dictionary import build_discovery_dictionary

    entry = build_discovery_dictionary(
        "identify the operational record",
        {
            "role": "transactional_record_candidate",
            "tables": [
                {"table_id": "T00001", "validation": "live_row_count_checked"},
                {"table_id": "T00002", "validated": False},
            ],
            "business_concept_evidence": {
                "hypotheses": [
                    {"table_id": "T00001", "concept": "inventory"},
                    {"table_id": "T00002", "concept": "sales"},
                ]
            },
        },
        {"table_identity_map": {
            "T00001": {"schema": "dbo", "table": "X123"},
            "T00002": {"schema": "dbo", "table": "Q9"},
        }},
        snapshot_id=7,
    )

    assert entry["tables"] == ["dbo.X123"]
    assert entry["concepts"] == ["transactional_record_candidate", "inventory"]
    assert entry["evidence_status"] == "discovery_candidates_live_row_count_checked_business_role_unverified"

def test_dictionary_keeps_recent_entries_for_model_semantic_matching_without_name_overlap():
    entries = [
        {"version": DICTIONARY_VERSION, "reusable_as_fact": False,
         "tables": ["dbo.PreviouslyDiscovered"], "intent": "same semantic intent"},
        {"version": DICTIONARY_VERSION, "reusable_as_fact": False,
         "tables": ["dbo.Other"], "intent": "different intent"},
    ]

    result = relevant_dictionary_entries(entries, {"dbo.CurrentCandidate"})

    assert [item["intent"] for item in result] == [
        "same semantic intent", "different intent"
    ]

def test_unresolved_question_still_creates_a_non_authoritative_dictionary_entry():
    from app.analysis.question_dictionary import build_unresolved_dictionary

    entry = build_unresolved_dictionary(
        "How is the unknown metric calculated?",
        {"intent": "identify the formula for a derived metric",
         "concepts": ["derived metric"]},
        snapshot_id=13,
    )

    assert entry["snapshot_id"] == 13
    assert entry["intent"] == "identify the formula for a derived metric"
    assert entry["tables"] == []
    assert entry["evidence_status"] == "insufficient_evidence"
    assert entry["reusable_as_fact"] is False
    assert "unknown metric" not in str(entry)


def test_dictionary_persists_open_vocabulary_formula_intent_without_confidence_claims():
    entry = build_question_dictionary(
        "Explain the derived operating result",
        "SELECT SUM(t.V1) AS metric FROM dbo.X123 AS t",
        {
            "intent": "explain a derived operating measure",
            "concepts": ["derived operating result"],
            "operation": "formula_analysis",
            "measures": ["primary inflow", "recognized outflow"],
            "dimensions": ["accounting period"],
            "formula_components": ["gross contribution", "adjustments", "operating costs"],
            "evidence_requirements": ["identify source records", "verify join coverage"],
            "ambiguities": ["treatment of reversals is unknown"],
            "confidence": "high",
        },
        snapshot_id=81,
    )

    assert entry["operation"] == "formula_analysis"
    assert entry["measures"] == ["primary inflow", "recognized outflow"]
    assert entry["dimensions"] == ["accounting period"]
    assert entry["formula_components"] == [
        "gross contribution", "adjustments", "operating costs"
    ]
    assert entry["evidence_requirements"] == [
        "identify source records", "verify join coverage"
    ]
    assert entry["ambiguities"] == ["treatment of reversals is unknown"]
    assert "confidence" not in entry
    assert entry["reusable_as_fact"] is False


def test_unresolved_dictionary_preserves_semantic_formula_hypotheses_safely():
    from app.analysis.question_dictionary import build_unresolved_dictionary

    entry = build_unresolved_dictionary(
        "How is the derived result determined?",
        {
            "intent": "discover a derived measure formula",
            "concepts": ["derived result"],
            "operation": "formula_analysis",
            "formula_components": ["source measure", "adjustment"],
            "evidence_requirements": ["trace source records"],
        },
        snapshot_id=82,
    )

    assert entry["operation"] == "formula_analysis"
    assert entry["formula_components"] == ["source measure", "adjustment"]
    assert entry["evidence_requirements"] == ["trace source records"]
    assert entry["tables"] == []
    assert entry["evidence_status"] == "insufficient_evidence"


def test_discovery_dictionary_retains_open_vocabulary_formula_intent():
    from app.analysis.question_dictionary import build_discovery_dictionary

    entry = build_discovery_dictionary(
        "Explain a derived measure in this database",
        {
            "role": "unknown",
            "operation": "formula_analysis",
            "measures": ["input flow", "recognized deductions"],
            "dimensions": ["period"],
            "formula_components": ["gross contribution", "adjustments"],
            "evidence_requirements": ["trace source records", "validate join coverage"],
            "ambiguities": ["reversal treatment not established"],
            "tables": [
                {"table_id": "T1", "validation": "live_row_count_checked"}
            ],
        },
        {
            "table_identity_map": {
                "T1": {"schema": "dbo", "table": "X1"}
            }
        },
        snapshot_id=83,
    )

    assert entry["operation"] == "formula_analysis"
    assert entry["measures"] == ["input flow", "recognized deductions"]
    assert entry["dimensions"] == ["period"]
    assert entry["formula_components"] == ["gross contribution", "adjustments"]
    assert entry["evidence_requirements"] == [
        "trace source records", "validate join coverage"
    ]
    assert entry["ambiguities"] == ["reversal treatment not established"]
    assert entry["tables"] == ["dbo.X1"]
    assert entry["reusable_as_fact"] is False



def test_question_fingerprint_normalizes_persian_arabic_letters_digits_and_punctuation():
    from app.analysis.question_dictionary import question_fingerprint, normalize_question

    first = "سود و زیان چطور محاسبه می شود؟ بازه ۱۴۰۵/۰۷/۲۹"
    second = "سود و زيان چطور محاسبه مي شود! بازه ۱۴۰۵/۰۷/۲۹"

    assert normalize_question(first) == normalize_question(second)
    assert question_fingerprint(first) == question_fingerprint(second)
    assert question_fingerprint("کد AB-12") != question_fingerprint("کد AB 12")


def test_all_dictionary_entry_types_share_the_canonical_question_fingerprint():
    from app.analysis.question_dictionary import (
        build_discovery_dictionary,
        build_unresolved_dictionary,
        question_fingerprint,
    )

    first = "فهرست جدول‌های مرتبط با فروش"
    equivalent = "فهرست جدول هاي مرتبط با فروش؟"
    expected = question_fingerprint(first)

    query_entry = build_question_dictionary(
        first, "SELECT t.C1 FROM dbo.T1 AS t",
    )
    unresolved_entry = build_unresolved_dictionary(equivalent)
    discovery_entry = build_discovery_dictionary(
        equivalent, {"tables": []}, {"table_identity_map": {}},
    )

    assert query_entry["question_fingerprint"] == expected
    assert unresolved_entry["question_fingerprint"] == expected
    assert discovery_entry["question_fingerprint"] == expected


def test_semantic_unit_currency_scale_and_grain_are_persisted_as_unverified():
    entry = build_question_dictionary(
        "Compare monthly quantities",
        "SELECT SUM(t.Q1) AS quantity FROM dbo.T1 AS t",
        {
            "unit": {"value": "piece", "validated": True},
            "currency": {"value": "USD", "validated": True},
            "scale": {"value": "1", "validated": True},
            "time_grain": {"value": "month", "validated": True},
            "measure_grain": {"value": "invoice_line", "validated": True},
        },
    )

    for field, value in {
        "unit": "piece",
        "currency": "USD",
        "scale": "1",
        "time_grain": "month",
        "measure_grain": "invoice_line",
    }.items():
        assert entry[field] == {"value": value, "validated": False}
