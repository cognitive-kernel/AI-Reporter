from app.observability import (
    observe_llm_call, observe_request, observe_retrieval,
    observe_sql_guard_rejection, observe_sql_repair, snapshot,
)


def test_observability_exposes_low_cardinality_operational_metrics():
    before = snapshot()
    observe_request("GET", 200, 12.5)
    observe_llm_call(80, 120, failed=False)
    observe_retrieval(5)
    observe_sql_guard_rejection()
    observe_sql_repair()
    observe_sql_repair(succeeded=True)
    after = snapshot()
    assert after["requests_total"] == before["requests_total"] + 1
    assert after["llm_calls_total"] == before["llm_calls_total"] + 1
    assert after["llm_input_tokens_estimated_total"] == before["llm_input_tokens_estimated_total"] + 120
    assert after["retrieval_candidates_total"] == before["retrieval_candidates_total"] + 5
    assert after["sql_guard_rejections_total"] == before["sql_guard_rejections_total"] + 1
    assert after["sql_repairs_attempted_total"] == before["sql_repairs_attempted_total"] + 1
    assert after["sql_repairs_succeeded_total"] == before["sql_repairs_succeeded_total"] + 1


def test_scan_job_metrics_record_outcomes_and_duration():
    from app.observability import observe_scan_job, snapshot

    before = snapshot()
    observe_scan_job("succeeded", 125.5)
    observe_scan_job("failed", 250)
    observe_scan_job("cancelled", 10)
    after = snapshot()

    assert after["scan_jobs_total"] == before["scan_jobs_total"] + 3
    assert after["scan_job_failures_total"] == before["scan_job_failures_total"] + 1
    assert after["scan_job_cancelled_total"] == before["scan_job_cancelled_total"] + 1
    assert after["scan_job_duration_ms_total"] >= before["scan_job_duration_ms_total"] + 385


def test_context_budget_rejections_are_counted_without_prompt_labels():
    from app.observability import observe_context_budget_rejection, snapshot

    before = snapshot()["prompt_context_budget_rejections_total"]
    observe_context_budget_rejection()
    after = snapshot()["prompt_context_budget_rejections_total"]
    assert after == before + 1


def test_unknown_http_methods_share_one_bounded_metric_label():
    before = snapshot()
    observe_request("CUSTOM-" + ("x" * 1000), 200, 1)
    observe_request("ANOTHER-UNKNOWN-METHOD", 200, 1)
    after = snapshot()

    assert after["status_counts"]["OTHER 200"] == (
        before["status_counts"].get("OTHER 200", 0) + 2
    )
    assert len(after["status_counts"]) <= len(before["status_counts"]) + 1
