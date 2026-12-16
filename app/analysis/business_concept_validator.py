"""Read-only, evidence-producing validation for business-concept hypotheses.

The validator measures row existence and non-null coverage for metadata-derived
semantic columns. It deliberately does not claim that aggregate shape proves a
business meaning; validated remains false until business rules/examples are
independently confirmed.
"""
from collections import defaultdict
import re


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
    connection, concept_evidence, profile, snapshot, timeout=30, max_candidates=50
):
    """Run bounded aggregate-only SELECTs for concept candidates.

    No raw cell values are selected, persisted, or returned. A successful query
    validates only row presence and semantic-column coverage, not business meaning.
    """
    if timeout < 1 or max_candidates < 1:
        raise ValueError("timeout and max_candidates must be positive")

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
    candidates = candidates[:max_candidates]

    results = []
    cursor = connection.cursor()
    try:
        for concept, candidate in candidates:
            table_id = str(candidate.get("table_id") or "")
            identity = identities.get(table_id, {})
            schema = str(identity.get("schema") or "")
            table_name = str(identity.get("table") or "")
            table_key = (schema.casefold(), table_name.casefold())
            table_meta = catalog_tables.get(table_key)
            profile_table = tables_by_id.get(table_id)
            if not table_meta or not profile_table or concept not in CONCEPT_ROLES:
                results.append({
                    "concept": concept, "table_id": table_id,
                    "status": "rejected", "validated": False,
                    "reason": "candidate_identity_or_concept_not_in_catalog",
                })
                continue

            role_columns = defaultdict(list)
            for column in profile_table.get("columns", []):
                if not isinstance(column, dict):
                    continue
                column_name = str(column.get("column") or "")
                if (not column_name or
                        column_name.casefold() not in catalog_columns[table_key]):
                    continue
                for role in set(column.get("semantic_roles", [])) & CONCEPT_ROLES[concept]:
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
                cursor.timeout = timeout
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
                    "validation_scope": "aggregate_row_presence_and_column_coverage_only",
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
        cursor.close()

    return {
        "method": "business_concept_read_only_aggregate_validation_v1",
        "candidate_count": len(candidates),
        "validated_concept_count": 0,
        "results": results,
        "raw_values_disclosed": False,
    }
