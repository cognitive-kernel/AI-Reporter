from app.services.sql_planner import SqlPlanner


def test_sql_planner_builds_evidence_bound_read_only_prompt():
    messages = SqlPlanner().build_messages(
        schema_context='{"tables":[{"id":"T1"}]}',
        lifecycle_hypotheses_context=[],
        live_status_context=None,
        resolved_date_context={"explicit_dates": [], "named_month_ranges": []},
        question="مجموع فروش چقدر است؟",
        question_plan={"action": "data_report", "semantic_operation": "sum"},
        business_rule_intent={"rules": [], "relevant_rule_ids": []},
        approved_business_rules_context=[],
    )

    assert messages[0]["role"] == "system"
    assert "one read-only T-SQL SELECT query" in messages[0]["content"]
    assert "Base tables and validated views may be queried with SELECT" in messages[0]["content"]
    assert "must never be executed" in messages[0]["content"]
    assert messages[-1]["role"] == "user"
    assert "مجموع فروش" in messages[1]["content"]
