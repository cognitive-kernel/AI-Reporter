"""Independent, aggregate-only tests for open-vocabulary database hypotheses.

The model may propose falsifiable statistical constraints, but SQL Server computes
all measurements. Passing constraints supports only those constraints; it never
proves a business label or semantic interpretation.
"""
from collections import defaultdict
import math
import re
import time


_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}
_NONCOMPARABLE_TYPES = {
    "text", "ntext", "image", "xml", "geography", "geometry",
    "hierarchyid", "sql_variant",
}
_ALLOWED_METRICS = {
    "nonnull_ratio", "distinct_ratio", "min", "max", "mean", "stddev",
}
_ALLOWED_OPERATORS = {"gte", "lte", "eq", "between"}


def _quote(identifier):
    value = str(identifier or "")
    if not value or any(char in value for char in "\x00\r\n"):
        raise ValueError("Invalid SQL identifier in catalog evidence")
    return "[" + value.replace("]", "]]") + "]"


def _catalog_tables(snapshot):
    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    return {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("table_name") or "").casefold()): item
        for item in catalog.get("table_details", [])
        if item.get("schema_name") and item.get("table_name")
    }


def _safe_database_error(exc):
    """Expose bounded driver diagnostics, never query parameters or row values."""
    args = getattr(exc, "args", ())
    first_arg = str(args[0]) if args and args[0] is not None else ""
    sqlstate = first_arg if re.fullmatch(r"[A-Z0-9]{5}", first_arg) else None
    detail = args[1] if sqlstate and len(args) > 1 else str(exc)
    message = " ".join(str(detail).split())[:500]
    return {"error_type": type(exc).__name__, "sqlstate": sqlstate,
            "error_message": message}


def _finite_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _validated_plan(plan, allowed_column_ids):
    """Keep only generic, bounded numeric assertions over current opaque references."""
    if not isinstance(plan, dict):
        return []
    checks = plan.get("checks", [])
    if not isinstance(checks, list):
        return []
    result = []
    for item in checks[:12]:
        if not isinstance(item, dict):
            continue
        column_id = item.get("column_id")
        metric = item.get("metric")
        operator = item.get("operator")
        if (not isinstance(column_id, str) or column_id not in allowed_column_ids
                or not isinstance(metric, str) or metric not in _ALLOWED_METRICS
                or not isinstance(operator, str) or operator not in _ALLOWED_OPERATORS):
            continue
        check = {"column_id": column_id, "metric": metric, "operator": operator}
        if operator == "between":
            lower = _finite_number(item.get("lower"))
            upper = _finite_number(item.get("upper"))
            if lower is None or upper is None or lower > upper:
                continue
            check.update({"lower": lower, "upper": upper})
        else:
            value = _finite_number(item.get("value"))
            if value is None:
                continue
            check["value"] = value
        result.append(check)
    return result


def _evaluate_check(check, measured):
    metric = check["metric"]
    actual = measured.get(metric)
    if actual is None:
        return {"status": "insufficient_evidence", "actual": None}
    if check["operator"] == "between":
        passed = check["lower"] <= actual <= check["upper"]
        expected = {"lower": check["lower"], "upper": check["upper"]}
    else:
        expected_value = check["value"]
        if check["operator"] == "gte":
            passed = actual >= expected_value
        elif check["operator"] == "lte":
            passed = actual <= expected_value
        else:
            passed = math.isclose(actual, expected_value, rel_tol=1e-6, abs_tol=1e-9)
        expected = expected_value
    return {
        "status": "supported" if passed else "contradicted",
        "actual": actual,
        "expected": expected,
        "metric": metric,
        "operator": check["operator"],
        "column_id": check["column_id"],
    }


def validate_business_concept_candidates(
    connection, concept_evidence, profile, snapshot, timeout=30, max_candidates=50,
    max_elapsed_seconds=60,
):
    """Run bounded SELECT aggregates and independently evaluate generic hypothesis tests.

    No raw cell values are selected, persisted, or returned. Business meaning is
    never marked validated, even when every model-proposed constraint passes.
    """
    if timeout < 1 or max_candidates < 1 or max_elapsed_seconds < 1:
        raise ValueError("timeout, max_candidates and max_elapsed_seconds must be positive")

    identities = profile.get("table_identity_map", {})
    tables_by_id = {
        str(item.get("table_id")): item
        for item in profile.get("tables", [])
        if isinstance(item, dict) and item.get("table_id")
    }
    catalog_tables = _catalog_tables(snapshot)
    catalog_columns = defaultdict(set)
    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    for item in catalog.get("columns", []):
        key = (str(item.get("schema_name") or "").casefold(),
               str(item.get("object_name") or "").casefold())
        if item.get("column_name"):
            catalog_columns[key].add(str(item["column_name"]).casefold())

    concepts = (concept_evidence or {}).get("concepts", {})
    candidates = []
    for concept, items in concepts.items():
        for item in items:
            if isinstance(item, dict):
                candidates.append((str(concept), item))
    candidate_count = len(candidates)
    candidates = candidates[:max_candidates]

    results = []
    started_at = time.monotonic()
    deadline = started_at + max_elapsed_seconds
    connection.timeout = timeout
    cursor = None
    budget_exhausted = False
    try:
        for index, (concept, candidate) in enumerate(candidates):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                budget_exhausted = True
                results.extend({
                    "concept": pending_concept,
                    "table_id": str(pending_candidate.get("table_id") or ""),
                    "status": "not_attempted_time_budget",
                    "validated": False,
                    "reason": "concept_validation_time_budget_exhausted",
                } for pending_concept, pending_candidate in candidates[index:])
                break
            connection.timeout = max(1, min(timeout, int(remaining)))
            table_id = str(candidate.get("table_id") or "")
            identity = identities.get(table_id, {})
            schema = str(identity.get("schema") or "")
            table_name = str(identity.get("table") or "")
            table_key = (schema.casefold(), table_name.casefold())
            table_meta = catalog_tables.get(table_key)
            profile_table = tables_by_id.get(table_id)
            if not table_meta or not profile_table:
                results.append({
                    "concept": concept, "table_id": table_id,
                    "status": "rejected", "validated": False,
                    "reason": "candidate_identity_not_in_catalog",
                })
                continue

            requested_column_ids = candidate.get("column_ids")
            requested_column_ids = (
                {str(value) for value in requested_column_ids if isinstance(value, str)}
                if isinstance(requested_column_ids, list) else None
            )
            selected = []
            seen = set()
            for column_index, column in enumerate(profile_table.get("columns", []), start=1):
                if not isinstance(column, dict):
                    continue
                opaque_column_id = f"{table_id}:C{column_index:04d}"
                if requested_column_ids is not None and opaque_column_id not in requested_column_ids:
                    continue
                name = str(column.get("column") or "")
                key = name.casefold()
                if name and key in catalog_columns[table_key] and key not in seen:
                    seen.add(key)
                    selected.append({
                        "column_id": opaque_column_id,
                        "name": name,
                        "data_type": str(column.get("data_type") or "").casefold(),
                    })

            if not selected:
                results.append({
                    "concept": concept, "table_id": table_id,
                    "status": "insufficient_evidence", "validated": False,
                    "reason": "no_catalog_backed_semantic_columns",
                })
                continue

            allowed_ids = {item["column_id"] for item in selected}
            checks = _validated_plan(candidate.get("validation_plan"), allowed_ids)
            projection = ["COUNT_BIG(*) AS [row_count]"]
            selected_by_id = {item["column_id"]: item for item in selected}
            distinct_ids = {
                check["column_id"] for check in checks
                if check["metric"] == "distinct_ratio"
                and selected_by_id[check["column_id"]]["data_type"] not in _NONCOMPARABLE_TYPES
            }
            numeric_stat_ids = {
                check["column_id"] for check in checks
                if check["metric"] in {"min", "max", "mean", "stddev"}
                and selected_by_id[check["column_id"]]["data_type"] in _NUMERIC_TYPES
            }
            for column_index, column in enumerate(selected):
                quoted = _quote(column["name"])
                prefix = f"c{column_index:03d}"
                projection.extend([
                    f"SUM(CASE WHEN {quoted} IS NULL THEN CONVERT(bigint,0) ELSE CONVERT(bigint,1) END) AS [{prefix}_nonnull]",
                ])
                if column["column_id"] in distinct_ids:
                    projection.append(f"COUNT(DISTINCT {quoted}) AS [{prefix}_distinct]")
                if column["column_id"] in numeric_stat_ids:
                    projection.extend([
                        f"MIN(TRY_CONVERT(float,{quoted})) AS [{prefix}_min]",
                        f"MAX(TRY_CONVERT(float,{quoted})) AS [{prefix}_max]",
                        f"AVG(TRY_CONVERT(float,{quoted})) AS [{prefix}_mean]",
                        f"STDEV(TRY_CONVERT(float,{quoted})) AS [{prefix}_stddev]",
                    ])

            sql = (
                "SELECT " + ", ".join(projection) + " FROM " +
                _quote(schema) + "." + _quote(table_name)
            )
            try:
                if cursor is None:
                    cursor = connection.cursor()
                cursor.execute(sql)
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("aggregate query returned no row")
                row_count = int(row[0] or 0)
                column_evidence = []
                measured_by_id = {}
                offset = 1
                for column in selected:
                    nonnull = int(row[offset] or 0)
                    offset += 1
                    distinct = None
                    numeric_stats = {}
                    if column["column_id"] in distinct_ids:
                        distinct = int(row[offset] or 0)
                        offset += 1
                    if column["column_id"] in numeric_stat_ids:
                        for metric in ("min", "max", "mean", "stddev"):
                            value = row[offset]
                            offset += 1
                            numeric_stats[metric] = (
                                _finite_number(value) if value is not None else None
                            )
                    stats = {
                        "nonnull_count": nonnull,
                        "nonnull_ratio": nonnull / row_count if row_count else 0.0,
                        "distinct_count": distinct,
                        "distinct_ratio": (
                            distinct / nonnull if distinct is not None and nonnull else
                            (0.0 if distinct == 0 else None)
                        ),
                        **numeric_stats,
                    }
                    measured_by_id[column["column_id"]] = stats
                    column_evidence.append({
                        "role": "profiled_column",
                        "column_id": column["column_id"],
                        "column": column["name"],
                        "nonnull_count": nonnull,
                        "nonnull_ratio": stats["nonnull_ratio"],
                        **({"distinct_count": distinct,
                            "distinct_ratio": stats["distinct_ratio"]}
                           if column["column_id"] in distinct_ids else {}),
                        **numeric_stats,
                    })

                evaluated = [
                    _evaluate_check(check, measured_by_id[check["column_id"]])
                    for check in checks
                ]
                supported = [item for item in evaluated if item["status"] == "supported"]
                contradicted = [item for item in evaluated if item["status"] == "contradicted"]
                insufficient = [item for item in evaluated
                                if item["status"] == "insufficient_evidence"]
                if not checks:
                    hypothesis_status = "measured_without_falsifiable_plan"
                elif supported and contradicted:
                    hypothesis_status = "mixed_evidence"
                elif contradicted:
                    hypothesis_status = "hypothesis_contradicted_by_measured_constraints"
                elif supported and not insufficient:
                    hypothesis_status = "hypothesis_supported_by_measured_constraints"
                else:
                    hypothesis_status = "insufficient_evidence"

                results.append({
                    "concept": concept,
                    "table_id": table_id,
                    "status": "live_sql_verified" if row_count else "empty_table",
                    "row_count": row_count,
                    "column_evidence": column_evidence,
                    "hypothesis_test_status": hypothesis_status,
                    "supporting_evidence": supported,
                    "contradicting_evidence": contradicted,
                    "unresolved_checks": insufficient,
                    "validation_plan_check_count": len(checks),
                    "sql": sql,
                    "validated": False,
                    "validated_business_meaning": False,
                    "concept_role_mapping_available": False,
                    "validation_scope": (
                        "independent_generic_statistical_constraints_only_not_semantic_truth"
                        if checks else
                        "row_presence_and_column_coverage_only_not_semantic_truth"
                    ),
                    "raw_values_disclosed": False,
                })
            except Exception as exc:
                results.append({
                    "concept": concept, "table_id": table_id,
                    "schema": schema, "table": table_name,
                    "status": "query_failed", "validated": False,
                    **_safe_database_error(exc),
                })
    finally:
        if cursor is not None:
            cursor.close()

    return {
        "method": "open_vocabulary_independent_aggregate_hypothesis_tests_v1",
        "candidate_count": candidate_count,
        "attempted_candidate_count": sum(
            item.get("status") in {"live_sql_verified", "empty_table", "query_failed"}
            for item in results
        ),
        "candidate_limit_truncated_count": max(0, candidate_count - len(candidates)),
        "time_budget_seconds": max_elapsed_seconds,
        "elapsed_seconds": round(time.monotonic() - started_at, 3),
        "time_budget_exhausted": budget_exhausted,
        "validated_concept_count": 0,
        "results": results,
        "raw_values_disclosed": False,
    }
