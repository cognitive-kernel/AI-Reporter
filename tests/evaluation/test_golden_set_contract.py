import json
from pathlib import Path


DATASET = Path(__file__).parent.parent / "fixtures" / "golden_questions.fa.json"


def test_golden_set_has_sixty_two_bilingual_cases_and_expected_contracts():
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    cases = payload["cases"]
    assert payload["version"] == "1.1"
    assert len(cases) == 62
    assert len({case["id"] for case in cases}) == 62
    assert {case["language"] for case in cases} == {"fa", "en"}
    assert sum(case["language"] == "fa" for case in cases) == 31
    assert sum(case["language"] == "en" for case in cases) == 31
    for case in cases:
        assert case["question"].strip()
        if case["expected_action"] == "catalog_query":
            assert case["expected_catalog_collection"]
        else:
            assert case["expected_result_columns"]
            assert isinstance(case["expected_table_roles"], list)
            assert isinstance(case["expected_sql_features"], list)
        assert case["expected_action"] in {
            "catalog_query", "semantic_discovery", "stored_value_search",
            "document_lifecycle", "data_report", "clarify",
        }
        assert case["expected_operation"] in {
            "unknown", "lookup", "list", "count", "sum", "average", "minimum",
            "maximum", "grouped_count", "grouped_sum", "grouped_average",
            "distribution", "trend", "comparison", "existence", "scalar", "describe",
            "relationships",
        }
