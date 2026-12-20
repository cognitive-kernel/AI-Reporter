"""Read-only, evidence-producing validation for business-concept hypotheses.

The validator measures row existence and non-null coverage for metadata-derived
semantic columns. It deliberately does not claim that aggregate shape proves a
business meaning; validated remains false until business rules/examples are
independently confirmed.
"""
from collections import defaultdict
import re
import time


CONCEPT_ROLES = {
    "sales": {"document", "amount", "date", "customer", "product"},
    "purchase": {"document", "amount", "date", "supplier", "product"},
    "inventory": {"product", "quantity", "warehouse", "date"},
    "finance": {"document", "amount", "date", "status"},
    "customer": {"customer"},
    "supplier": {"supplier"},
    "product": {"product"},
    "document": {"document"},
    "amount": {"amount"},
    "quantity": {"quantity"},
    "date": {"date"},
    "warehouse": {"warehouse"},
    "status": {"status"},
}


def _quote(identifier):
    value = str(identifier or "")
    if not value or any(char in value for char in "\x00\r\n"):
        raise ValueError("Invalid SQL identifier in catalog evidence")
    return "[" + value.replace("]", "]]") + "]"


def _catalog_tables(snapshot):
    catalog = snapshot.get("catalog", {}) if isinstance(snapshot, dict) else {}
    return {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("table_name") or "").casefold()):
        item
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


def validate_business_concept_candidates(
    connection, concept_evidence, profile, snapshot, timeout=30, max_candidates=50,
    max_elapsed_seconds=60,
):
    """Run bounded aggregate-only SELECTs for concept candidates.

    No raw cell values are selected, persisted, or returned. A successful query
    validates only row presence and semantic-column coverage, not business meaning.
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

            # Known semantic roles can focus the aggregate. Newly inferred
            # concepts must remain eligible: for them, measure only the
            # catalog-backed profiled-column coverage without inventing a role.
            expected_roles = CONCEPT_ROLES.get(concept)
            role_columns = defaultdict(list)
            for column in profile_table.get("columns", []):
                if not isinstance(column, dict):
                    continue
                column_name = str(column.get("column") or "")
                if (not column_name or
                        column_name.casefold() not in catalog_columns[table_key]):
                    continue
                observed_roles = set(column.get("semantic_roles", []))
                selected_roles = (
                    observed_roles & expected_roles if expected_roles
                    else {"candidate_feature"}
                )
                for role in selected_roles:
                    role_columns[role].append(column_name)

            selected = []
            seen = set()
            for role in sorted(role_columns):
                for name in role_columns[role]:
                    key = name.casefold()
                    if key not in seen:
                        seen.add(key)
                        selected.append((role, name))
            if not selected:
                results.append({
                    "concept": concept, "table_id": table_id,
                    "status": "insufficient_evidence", "validated": False,
                    "reason": "no_catalog_backed_semantic_columns",
                })
                continue

            projection = [
                "COUNT_BIG(*) AS [row_count]",
                *[
                    "SUM(CASE WHEN " + _quote(name) +
                    " IS NULL THEN CONVERT(bigint,0) ELSE CONVERT(bigint,1) END) AS " +
                    _quote("nonnull_" + str(index))
                    for index, (_, name) in enumerate(selected)
                ],
            ]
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
                for index, (role, name) in enumerate(selected, start=1):
                    nonnull = int(row[index] or 0)
                    column_evidence.append({
                        "role": role, "column": name,
                        "nonnull_count": nonnull,
                        "nonnull_ratio": (nonnull / row_count) if row_count else 0.0,
                    })
                results.append({
                    "concept": concept, "table_id": table_id,
                    "schema": schema, "table": table_name,
                    "status": "live_sql_verified" if row_count else "empty_table",
                    "row_count": row_count,
                    "column_evidence": column_evidence,
                    "sql": sql,
                    "validated": False,
                    "validation_scope": (
                        "aggregate_row_presence_and_column_coverage_only"
                        if expected_roles else
                        "candidate_table_row_presence_and_profiled_column_coverage_only"
                    ),
                    "concept_role_mapping_available": bool(expected_roles),
                    "required_follow_up": [
                        "business_rule_validation",
                        "known_example_reconciliation",
                        "relationship_semantics_validation",
                    ],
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
        "method": "business_concept_read_only_aggregate_validation_v2_budgeted",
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
