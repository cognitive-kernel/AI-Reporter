"""Conservative document-lifecycle candidate discovery from catalog and data shape.

Column names are optional clues. A low-cardinality field becomes a state candidate
only when it appears in a document/process-shaped table with date and relationship
evidence. Every candidate remains unverified until live values and transition rules
are independently examined.
"""
import re
import time
import unicodedata

from app.analysis.data_profiler import (
    DATE_TYPES,
    NUMERIC_TYPES,
    SENSITIVE_NAME,
    TEXT_TYPES,
)
from app.sqlserver.query import execute_select


MAX_LIFECYCLE_CANDIDATES = 100
MAX_STATE_COLUMNS_PER_TABLE = 12
MAX_RECOGNIZED_STATUS_TERMS = 24
MAX_LIVE_STATUS_COLUMNS = 12
MAX_DISTINCT_STATUS_LABELS = 8
MAX_STATUS_LABEL_LENGTH = 48


def _is_categorical_state_shape(column):
    """Recognize only bounded categorical shape, never semantic state meaning."""
    if not isinstance(column, dict):
        return False
    name = str(column.get("column") or "")
    data_type = str(column.get("data_type") or "").casefold()
    if not name or SENSITIVE_NAME.search(name):
        return False
    if data_type not in (TEXT_TYPES | NUMERIC_TYPES):
        return False
    try:
        non_null = int(column.get("sample_non_null_count") or 0)
        distinct = int(column.get("sample_distinct_count") or 0)
        ratio = float(column.get("sample_distinct_ratio"))
    except (TypeError, ValueError):
        return False
    return (
        non_null >= 3
        and 2 <= distinct <= 12
        and 0 < ratio <= 0.4
    )


def discover_document_lifecycle(profile, snapshot=None):
    """Find explicit or name-independent lifecycle candidates from safe evidence."""
    profile = profile if isinstance(profile, dict) else {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    catalog = snapshot.get("catalog") or {}

    fk_by_table = {}
    for fk in catalog.get("foreign_keys", []):
        parent = (
            str(fk.get("parent_schema") or "").casefold(),
            str(fk.get("parent_table") or "").casefold(),
        )
        referenced = (
            str(fk.get("referenced_schema") or "").casefold(),
            str(fk.get("referenced_table") or "").casefold(),
        )
        fk_by_table.setdefault(parent, []).append({
            "direction": "references",
            "column": fk.get("parent_column"),
            "referenced_column": fk.get("referenced_column"),
            "schema": fk.get("referenced_schema"),
            "table": fk.get("referenced_table"),
            "foreign_key": fk.get("foreign_key_name"),
            "validated": False,
        })
        fk_by_table.setdefault(referenced, []).append({
            "direction": "referenced_by",
            "column": fk.get("referenced_column"),
            "referencing_column": fk.get("parent_column"),
            "schema": fk.get("parent_schema"),
            "table": fk.get("parent_table"),
            "foreign_key": fk.get("foreign_key_name"),
            "validated": False,
        })

    relationship_count_by_table = {}
    for edge in (
        (profile.get("data_relationships") or {}).get("relationships") or []
    ):
        if not isinstance(edge, dict):
            continue
        for key in ("from_table_id", "to_table_id"):
            table_id = str(edge.get(key) or "")
            if table_id:
                relationship_count_by_table[table_id] = (
                    relationship_count_by_table.get(table_id, 0) + 1
                )

    candidates = []
    truncated = False
    for table in profile.get("tables", []):
        if not isinstance(table, dict):
            continue
        columns = [
            item for item in table.get("columns", [])
            if isinstance(item, dict)
        ]
        document_columns = [
            column for column in columns
            if "document" in (column.get("semantic_roles") or [])
        ]
        status_columns = [
            column for column in columns
            if "status" in (column.get("semantic_roles") or [])
            and not SENSITIVE_NAME.search(str(column.get("column") or ""))
        ]
        date_columns = [
            column for column in columns
            if "date" in (column.get("semantic_roles") or [])
        ]
        numeric_columns = [
            column for column in columns
            if str(column.get("data_type") or "").casefold() in NUMERIC_TYPES
        ]
        categorical_columns = [
            column for column in columns
            if _is_categorical_state_shape(column)
        ]
        explicit_status_names = {
            str(item.get("column") or "").casefold() for item in status_columns
        }
        categorical_state_columns = [
            column for column in categorical_columns
            if str(column.get("column") or "").casefold() not in explicit_status_names
        ]

        table_id = str(table.get("table_id") or "")
        schema = str(table.get("schema") or "")
        name = str(table.get("table") or "")
        neighbors = fk_by_table.get((schema.casefold(), name.casefold()), [])
        relationship_count = max(
            int(table.get("relationship_count") or 0),
            relationship_count_by_table.get(table_id, 0),
            len(neighbors),
        )

        # A document role is direct but may depend on names. Opaque tables can
        # still qualify from a date + numeric measure + independently observed
        # relationship + low-cardinality categorical shape.
        explicit_document_shape = bool(document_columns)
        opaque_process_shape = (
            not document_columns
            and bool(date_columns)
            and bool(numeric_columns)
            and relationship_count > 0
        )
        if not (explicit_document_shape or opaque_process_shape):
            continue

        state_candidates = [
            *status_columns,
            *categorical_state_columns,
        ][:MAX_STATE_COLUMNS_PER_TABLE]
        if not state_candidates:
            continue

        observed_status_semantics = []
        for column in state_candidates:
            semantics = column.get("sample_value_semantics")
            if not isinstance(semantics, dict):
                continue
            concepts = sorted({
                str(value) for value in semantics.get("concepts", [])
                if str(value).strip()
            })[:MAX_RECOGNIZED_STATUS_TERMS]
            if concepts:
                observed_status_semantics.append({
                    "column": column.get("column"),
                    "recognized_concepts": concepts,
                    "matched_terms": semantics.get("matched_terms", {}),
                    "matched_sample_count": int(
                        semantics.get("matched_sample_count") or 0
                    ),
                    "evidence_scope": "bounded_sample_allowlisted_tokens",
                    "validated": False,
                })

        state_column_evidence = []
        for column in state_candidates:
            name_value = str(column.get("column") or "")
            explicit = column in status_columns
            state_column_evidence.append({
                "column": name_value,
                "evidence": (
                    "semantic_role_status"
                    if explicit else "low_cardinality_categorical_shape"
                ),
                "data_type": column.get("data_type"),
                "sample_non_null_count": column.get("sample_non_null_count"),
                "sample_distinct_count": column.get("sample_distinct_count"),
                "sample_distinct_ratio": column.get("sample_distinct_ratio"),
                "validated": False,
            })

        if not explicit_document_shape and not opaque_process_shape:
            continue
        candidate = {
            "table_id": table_id,
            "schema": schema,
            "table": name,
            "candidate_role": (
                "document_lifecycle_candidate"
                if explicit_document_shape
                else "opaque_process_lifecycle_candidate"
            ),
            "status_columns": [
                item.get("column") for item in status_columns
            ],
            "categorical_state_candidate_columns": [
                item.get("column") for item in categorical_state_columns
            ],
            "state_column_candidates": state_column_evidence,
            "document_columns": [
                item.get("column") for item in document_columns
            ],
            "date_columns": [
                item.get("column") for item in date_columns
            ],
            "numeric_columns": [
                item.get("column") for item in numeric_columns[:12]
            ],
            "observed_status_semantics": observed_status_semantics,
            "foreign_key_neighbors": neighbors[:30],
            "relationship_count": relationship_count,
            "evidence": [
                *(
                    ["document_semantic_column_role"]
                    if explicit_document_shape else []
                ),
                *(
                    ["date_numeric_relationship_shape"]
                    if opaque_process_shape else []
                ),
                *(
                    ["status_semantic_column_role"]
                    if status_columns else []
                ),
                *(
                    ["low_cardinality_categorical_column_shape"]
                    if categorical_state_columns else []
                ),
                *(
                    ["sampled_allowlisted_status_value_semantics"]
                    if observed_status_semantics else []
                ),
                *(
                    ["date_semantic_column_role"]
                    if date_columns else []
                ),
                *(
                    ["catalog_foreign_key_neighbors"]
                    if neighbors else []
                ),
                *(
                    ["sampled_data_relationships"]
                    if relationship_count_by_table.get(table_id, 0) else []
                ),
            ],
            "confidence": "low" if opaque_process_shape else "unverified",
            "validated": False,
            "required_validation": [
                "read_only_distinct_status_values",
                "read_only_status_frequency",
                "document_date_and_transition_order",
                "application_rules_or_user_confirmed_examples",
            ],
            "limitations": [
                "A low-cardinality field is only a possible state field; it may be a type, category or flag.",
                "Column roles and names do not establish the meaning or order of states.",
                "Sample frequencies are not population frequencies.",
                "No state transition is asserted without live values, a stable document key, temporal ordering and business rules.",
            ],
        }
        if len(candidates) < MAX_LIFECYCLE_CANDIDATES:
            candidates.append(candidate)
        else:
            truncated = True

    return {
        "method": "document_lifecycle_shape_candidates_v2",
        "candidates": candidates,
        "candidate_count": len(candidates),
        "truncated": truncated,
        "max_candidate_count": MAX_LIFECYCLE_CANDIDATES,
        "validated_transition_count": 0,
        "raw_values_disclosed": False,
    }


def _quote_identifier(value):
    text = str(value or "")
    if not text or any(ord(char) < 32 for char in text):
        raise ValueError("Invalid SQL identifier")
    return "[" + text.replace("]", "]]") + "]"


def _safe_status_label(value):
    """Keep short categorical labels while filtering common personal identifiers."""
    if value is None or isinstance(value, bool):
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    if not text or len(text) > MAX_STATUS_LABEL_LENGTH:
        return None
    if any(ord(char) < 32 for char in text):
        return None
    if re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text):
        return None
    if re.fullmatch(r"\+?[\d ()-]{7,}", text):
        return None
    if re.search(r"\d{9,}", text):
        return None
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        text,
    ):
        return None
    if not all(
        char.isalnum() or char.isspace() or char in "_-./:()"
        for char in text
    ):
        return None
    return text


def collect_live_status_frequencies(
    connection,
    profile,
    snapshot,
    lifecycle_evidence,
    timeout=5,
    max_elapsed_seconds=30,
    max_queries=20,
):
    """Read grouped status frequencies on demand without retaining raw rows.

    This reports observed category distribution and optional date bounds, not
    document transitions. Raw status labels are filtered and results are returned
    only to the current request; callers must not persist this payload.
    """
    profile = profile if isinstance(profile, dict) else {}
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    catalog = snapshot.get("catalog") or {}
    table_details = catalog.get("table_details") or []
    catalog_columns = catalog.get("columns") or []
    if not table_details or not catalog_columns:
        return {
            "method": "live_grouped_document_status_scan_v1",
            "status": "catalog_unavailable",
            "complete": False,
            "candidate_count": len((lifecycle_evidence or {}).get("candidates") or []),
            "eligible_status_column_count": 0,
            "scanned_status_column_count": 0,
            "failed_status_column_count": 0,
            "status_tables": [],
            "validated_transition_count": 0,
            "raw_rows_disclosed": False,
            "persisted": False,
        }

    catalog_tables = {
        (
            str(item.get("schema_name") or "").casefold(),
            str(item.get("table_name") or "").casefold(),
        )
        for item in table_details
        if isinstance(item, dict)
    }
    catalog_column_map = {}
    for item in catalog_columns:
        if not isinstance(item, dict):
            continue
        key = (
            str(item.get("schema_name") or "").casefold(),
            str(item.get("object_name") or "").casefold(),
        )
        catalog_column_map.setdefault(key, {})[
            str(item.get("column_name") or "").casefold()
        ] = {
            "column": item.get("column_name"),
            "data_type": str(item.get("data_type") or "").casefold(),
        }

    profile_tables = {
        str(item.get("table_id")): item
        for item in profile.get("tables", [])
        if isinstance(item, dict) and item.get("table_id")
    }
    planned = []
    skipped_sensitive = 0
    planning_truncated = False
    for candidate in (lifecycle_evidence or {}).get("candidates", []):
        if not isinstance(candidate, dict):
            continue
        table_id = str(candidate.get("table_id") or "")
        table_profile = profile_tables.get(table_id) or {}
        schema = str(candidate.get("schema") or table_profile.get("schema") or "")
        table_name = str(candidate.get("table") or table_profile.get("table") or "")
        identity = (schema.casefold(), table_name.casefold())
        if not schema or not table_name or identity not in catalog_tables:
            continue
        metadata = catalog_column_map.get(identity, {})
        profiled_columns = {
            str(item.get("column") or "").casefold(): item
            for item in table_profile.get("columns", [])
            if isinstance(item, dict)
        }
        candidate_state_columns = candidate.get("state_column_candidates") or [
            {"column": name}
            for name in (
                list(candidate.get("status_columns") or [])
                + list(candidate.get("categorical_state_candidate_columns") or [])
            )
        ]
        for state_column in candidate_state_columns:
            if (
                len(planned) >= min(
                    MAX_LIVE_STATUS_COLUMNS,
                    max(1, int(max_queries)),
                )
            ):
                planning_truncated = True
                break
            if not isinstance(state_column, dict):
                continue
            column_name = str(state_column.get("column") or "")
            column_key = column_name.casefold()
            catalog_item = metadata.get(column_key)
            profiled_item = profiled_columns.get(column_key) or {}
            data_type = str(
                (catalog_item or {}).get("data_type")
                or profiled_item.get("data_type")
                or ""
            ).casefold()
            if (
                not column_name
                or catalog_item is None
                or SENSITIVE_NAME.search(column_name)
                or data_type not in (TEXT_TYPES | NUMERIC_TYPES)
            ):
                skipped_sensitive += 1
                continue
            date_column = None
            for date_name in candidate.get("date_columns") or []:
                date_key = str(date_name or "").casefold()
                date_metadata = metadata.get(date_key)
                if (
                    date_metadata
                    and date_metadata.get("data_type") in DATE_TYPES
                    and not SENSITIVE_NAME.search(str(date_metadata.get("column") or ""))
                ):
                    date_column = str(date_metadata["column"])
                    break
            planned.append({
                "table_id": table_id,
                "schema": schema,
                "table": table_name,
                "column": str(catalog_item["column"]),
                "date_column": date_column,
                "candidate_role": candidate.get("candidate_role"),
                "column_evidence": state_column.get("evidence"),
            })

    started = time.monotonic()
    try:
        connection.timeout = max(1, min(int(timeout), 5))
    except (AttributeError, TypeError, ValueError):
        pass
    results = []
    failures = []
    budget_exhausted = False
    for item in planned:
        if time.monotonic() - started >= max(1, int(max_elapsed_seconds)):
            budget_exhausted = True
            break
        value_expression = (
            "TRY_CONVERT(nvarchar(128), "
            + "status_data." + _quote_identifier(item["column"]) + ")"
        )
        projections = [
            value_expression + " AS [status_value]",
            "COUNT_BIG(*) AS [row_count]",
        ]
        if item["date_column"]:
            date_expression = "status_data." + _quote_identifier(item["date_column"])
            projections.extend([
                "MIN(" + date_expression + ") AS [min_observed_date]",
                "MAX(" + date_expression + ") AS [max_observed_date]",
            ])
        sql = (
            "SELECT TOP (" + str(MAX_DISTINCT_STATUS_LABELS + 1) + ") "
            + ", ".join(projections)
            + " FROM " + _quote_identifier(item["schema"])
            + "." + _quote_identifier(item["table"]) + " AS status_data"
            + " WHERE status_data." + _quote_identifier(item["column"]) + " IS NOT NULL"
            + " GROUP BY " + value_expression
            + " ORDER BY COUNT_BIG(*) DESC, " + value_expression
        )
        try:
            result = execute_select(
                connection,
                sql,
                max_rows=MAX_DISTINCT_STATUS_LABELS + 1,
                timeout=connection.timeout,
            )
            rows = result.get("rows") or []
            distinct_values_truncated = (
                bool(result.get("truncated"))
                or len(rows) >= MAX_DISTINCT_STATUS_LABELS + 1
            )
            visible_rows = (
                rows[:MAX_DISTINCT_STATUS_LABELS]
                if distinct_values_truncated else rows
            )
            safe_rows = []
            redacted_count = 0
            for row in visible_rows:
                label = _safe_status_label(row.get("status_value"))
                if label is None:
                    redacted_count += 1
                    continue
                safe_rows.append({
                    "status_value": label,
                    "row_count": int(row.get("row_count") or 0),
                    "min_observed_date": (
                        row.get("min_observed_date").isoformat()
                        if hasattr(row.get("min_observed_date"), "isoformat")
                        else row.get("min_observed_date")
                    ),
                    "max_observed_date": (
                        row.get("max_observed_date").isoformat()
                        if hasattr(row.get("max_observed_date"), "isoformat")
                        else row.get("max_observed_date")
                    ),
                })
            results.append({
                **item,
                "status_values": safe_rows,
                "redacted_distinct_value_count": redacted_count,
                "distinct_values_truncated": distinct_values_truncated,
                "query_complete": not distinct_values_truncated,
                "evidence": "live_grouped_status_values_and_counts",
                "transition_order_validated": False,
            })
        except Exception as exc:
            failures.append({
                "table_id": item["table_id"],
                "column": item["column"],
                "error_type": type(exc).__name__,
            })

    elapsed = time.monotonic() - started
    if elapsed >= max(1, int(max_elapsed_seconds)):
        budget_exhausted = True
    scanned = len(results)
    complete = (
        bool(planned)
        and not skipped_sensitive
        and not budget_exhausted
        and not failures
        and scanned == len(planned)
        and all(item.get("query_complete") for item in results)
        and not planning_truncated
        and not (lifecycle_evidence or {}).get("truncated", False)
    )
    return {
        "method": "live_grouped_document_status_scan_v1",
        "status": (
            "complete" if complete
            else "no_eligible_status_columns" if not planned
            else "partial"
        ),
        "candidate_count": len((lifecycle_evidence or {}).get("candidates") or []),
        "eligible_status_column_count": len(planned),
        "scanned_status_column_count": scanned,
        "failed_status_column_count": len(failures),
        "skipped_sensitive_or_unavailable_column_count": skipped_sensitive,
        "planning_truncated": planning_truncated,
        "failures": failures[:50],
        "budget_exhausted": budget_exhausted,
        "elapsed_seconds": round(elapsed, 3),
        "complete": complete,
        "status_tables": results,
        "validated_transition_count": 0,
        "transition_order_validated": False,
        "raw_rows_disclosed": False,
        "grouped_status_labels_disclosed": True,
        "persisted": False,
        "policy": {
            "grouped_only": True,
            "max_distinct_status_values_per_column": MAX_DISTINCT_STATUS_LABELS,
            "max_status_value_length": MAX_STATUS_LABEL_LENGTH,
            "max_live_status_columns": MAX_LIVE_STATUS_COLUMNS,
            "sensitive_name_columns_excluded": True,
            "obvious_personal_identifiers_redacted": True,
            "no_transition_order_inference": True,
        },
    }
