import pytest

from app.services.question_planner import (
    QuestionPlanError,
    build_question_plan_messages,
    parse_question_plan,
)


def _plan(**updates):
    value = {
        "action": "catalog_query",
        "confidence": 0.94,
        "semantic_operation": "count",
        "catalog_request": {
            "collection": "tables",
            "operation": "count",
            "filters": {},
            "limit": 20,
        },
        "search_stored_values": False,
        "include_document_lifecycle": False,
        "clarifying_question": "",
        "rationale": "The requested fact is available in the scanned catalog.",
    }
    value.update(updates)
    return value


def test_required_aggregates_are_validated_and_deduplicated():
    parsed = parse_question_plan({
        "action": "data_report",
        "confidence": 0.9,
        "semantic_operation": "comparison",
        "required_aggregates": ["SUM", "COUNT", "SUM"],
    })
    assert parsed["required_aggregates"] == ["COUNT", "SUM"]


def test_invalid_semantic_operation_is_rejected():
    with pytest.raises(QuestionPlanError, match="semantic_operation_invalid"):
        parse_question_plan({
            "action": "data_report",
            "confidence": 0.9,
            "semantic_operation": "arbitrary_operation",
        })


def test_invalid_aggregate_function_is_rejected():
    with pytest.raises(QuestionPlanError, match="aggregates_invalid"):
        parse_question_plan({
            "action": "data_report",
            "confidence": 0.9,
            "semantic_operation": "sum",
            "required_aggregates": ["EXEC"],
        })


def test_catalog_plan_is_validated_and_limit_is_bounded():
    parsed = parse_question_plan(_plan(catalog_request={
        "collection": "tables", "operation": "list",
        "filters": {"schema": "dbo"}, "limit": 5000,
    }))
    assert parsed["action"] == "catalog_query"
    assert parsed["catalog_request"]["limit"] == 100
    assert parsed["catalog_request"]["filters"] == {"schema": "dbo"}


def test_model_can_choose_semantic_discovery_without_keyword_rules():
    parsed = parse_question_plan(_plan(
        action="semantic_discovery",
        catalog_request=None,
        semantic_operation="lookup",
    ))
    assert parsed["action"] == "semantic_discovery"
    assert parsed["catalog_request"] is None


def test_stored_value_search_action_enables_live_value_search():
    parsed = parse_question_plan(_plan(
        action="stored_value_search",
        catalog_request=None,
        search_stored_values=False,
    ))
    assert parsed["search_stored_values"] is True


def test_document_lifecycle_action_enables_lifecycle_evidence():
    parsed = parse_question_plan(_plan(
        action="document_lifecycle",
        catalog_request=None,
        include_document_lifecycle=False,
    ))
    assert parsed["include_document_lifecycle"] is True


@pytest.mark.parametrize("catalog_request", [
    {"collection": "arbitrary_sql", "operation": "list", "filters": {}, "limit": 20},
    {"collection": "tables", "operation": "execute", "filters": {}, "limit": 20},
    {"collection": "tables", "operation": "list", "filters": {"sql": "DROP"}, "limit": 20},
])
def test_catalog_plan_rejects_untrusted_actions_and_filters(catalog_request):
    with pytest.raises(QuestionPlanError):
        parse_question_plan(_plan(catalog_request=catalog_request))


def test_clarify_requires_a_user_facing_question():
    with pytest.raises(QuestionPlanError, match="clarifying_question_missing"):
        parse_question_plan(_plan(action="clarify", catalog_request=None))


def test_confidence_out_of_range_is_rejected():
    with pytest.raises(QuestionPlanError, match="confidence_out_of_range"):
        parse_question_plan(_plan(confidence=2))



def test_catalog_plan_can_target_views_as_database_objects():
    parsed = parse_question_plan(_plan(catalog_request={
        "collection": "views",
        "operation": "list",
        "filters": {"schema": "reporting"},
        "limit": 25,
    }))
    assert parsed["catalog_request"]["collection"] == "views"



def test_question_planner_receives_object_inventory_and_incomplete_scan_coverage():
    context = {
        "database_inventory": {
            "object_inventory": {
                "total_objects": 900,
                "tables": 120,
                "views": 30,
                "procedures": 40,
                "functions": 20,
            },
            "catalog_coverage": {
                "complete": False,
                "unavailable_areas": ["procedure_result_columns"],
            },
            "profile_coverage": {"truncated": True},
        },
        "available_catalog_collections": [
            "objects", "views", "procedure_result_columns", "function_signatures",
        ],
    }
    messages = build_question_plan_messages(
        "ساختار و خروجی آبجکت‌های گزارش‌گیری را تحلیل کن", context
    )

    assert "Do not classify by fixed keywords" in messages[0]["content"]
    assert "unavailable or unprofiled object is unknown, not absent" in messages[0]["content"]
    assert '"views": 30' in messages[1]["content"]
    assert '"procedure_result_columns"' in messages[1]["content"]



def test_distinct_count_is_an_allowed_semantic_operation():
    parsed = parse_question_plan({
        "action": "data_report",
        "confidence": 0.9,
        "semantic_operation": "distinct_count",
        "required_aggregates": ["COUNT"],
    })
    assert parsed["semantic_operation"] == "distinct_count"
    assert parsed["required_aggregates"] == ["COUNT"]


def test_question_planner_prompt_advertises_distinct_count_operation():
    messages = build_question_plan_messages("تعداد مشتریان یکتا را محاسبه کن", {})
    assert "distinct_count" in messages[0]["content"]
    assert "COUNT(DISTINCT column)" in messages[0]["content"]
