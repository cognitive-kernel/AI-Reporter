""""Low-cardinality, privacy-safe process metrics for service observability."""
import threading
from collections import Counter


_lock = threading.Lock()
_requests = 0
_failures = 0
_duration_ms_total = 0.0
_status_counts: Counter[str] = Counter()
_llm_calls = 0
_llm_errors = 0
_llm_duration_ms_total = 0.0
_llm_input_tokens_estimated = 0
_sql_guard_rejections = 0
_sql_repairs_attempted = 0
_sql_repairs_succeeded = 0
_retrieval_queries = 0
_retrieval_candidates_total = 0
_scan_jobs_total = 0
_scan_job_failures = 0
_scan_job_cancelled = 0
_scan_job_duration_ms_total = 0.0
_scan_job_status_counts: Counter[str] = Counter()
_context_budget_rejections = 0

_KNOWN_HTTP_METHODS = frozenset({
    "GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT",
})


def observe_request(method: str, status_code: int, duration_ms: float) -> None:
    global _requests, _failures, _duration_ms_total
    normalized_method = str(method or "").upper()
    if normalized_method not in _KNOWN_HTTP_METHODS:
        normalized_method = "OTHER"
    with _lock:
        _requests += 1
        _failures += int(status_code >= 500)
        _duration_ms_total += max(0.0, float(duration_ms))
        _status_counts[f"{normalized_method} {int(status_code)}"] += 1


def snapshot() -> dict:
    with _lock:
        return {
            "requests_total": _requests,
            "server_errors_total": _failures,
            "request_duration_ms_total": round(_duration_ms_total, 2),
            "status_counts": dict(_status_counts),
            "llm_calls_total": _llm_calls,
            "llm_errors_total": _llm_errors,
            "llm_duration_ms_total": round(_llm_duration_ms_total, 2),
            "llm_input_tokens_estimated_total": _llm_input_tokens_estimated,
            "sql_guard_rejections_total": _sql_guard_rejections,
            "sql_repairs_attempted_total": _sql_repairs_attempted,
            "sql_repairs_succeeded_total": _sql_repairs_succeeded,
            "retrieval_queries_total": _retrieval_queries,
            "retrieval_candidates_total": _retrieval_candidates_total,
            "scan_jobs_total": _scan_jobs_total,
            "scan_job_failures_total": _scan_job_failures,
            "scan_job_cancelled_total": _scan_job_cancelled,
            "scan_job_duration_ms_total": round(_scan_job_duration_ms_total, 2),
            "scan_job_status_counts": dict(_scan_job_status_counts),
            "prompt_context_budget_rejections_total": _context_budget_rejections,
        }


def observe_llm_call(duration_ms: float, input_tokens_estimated: int, failed: bool = False) -> None:
    global _llm_calls, _llm_errors, _llm_duration_ms_total, _llm_input_tokens_estimated
    with _lock:
        _llm_calls += 1
        _llm_errors += int(bool(failed))
        _llm_duration_ms_total += max(0.0, float(duration_ms))
        _llm_input_tokens_estimated += max(0, int(input_tokens_estimated))


def observe_sql_guard_rejection() -> None:
    global _sql_guard_rejections
    with _lock:
        _sql_guard_rejections += 1


def observe_sql_repair(succeeded: bool | None = None) -> None:
    global _sql_repairs_attempted, _sql_repairs_succeeded
    with _lock:
        if succeeded is None:
            _sql_repairs_attempted += 1
        elif succeeded:
            _sql_repairs_succeeded += 1


def observe_retrieval(candidate_count: int) -> None:
    global _retrieval_queries, _retrieval_candidates_total
    with _lock:
        _retrieval_queries += 1
        _retrieval_candidates_total += max(0, int(candidate_count))


def observe_scan_job(status: str, duration_ms: float) -> None:
    global _scan_jobs_total, _scan_job_failures, _scan_job_cancelled
    global _scan_job_duration_ms_total
    normalized = str(status or "unknown").casefold()
    if normalized not in {"succeeded", "failed", "cancelled"}:
        normalized = "unknown"
    with _lock:
        _scan_jobs_total += 1
        _scan_job_failures += int(normalized == "failed")
        _scan_job_cancelled += int(normalized == "cancelled")
        _scan_job_duration_ms_total += max(0.0, float(duration_ms))
        _scan_job_status_counts[normalized] += 1


def observe_context_budget_rejection() -> None:
    global _context_budget_rejections
    with _lock:
        _context_budget_rejections += 1
