"""Conservative document-lifecycle candidate discovery from catalog and data shape.

Column names are optional clues. A low-cardinality field becomes a state candidate
only when it appears in a document/process-shaped table with date and relationship
evidence. Every candidate remains unverified until live values and transition rules
are independently examined.
"""
from app.analysis.data_profiler import NUMERIC_TYPES, SENSITIVE_NAME, TEXT_TYPES


MAX_LIFECYCLE_CANDIDATES = 100
MAX_STATE_COLUMNS_PER_TABLE = 12
MAX_RECOGNIZED_STATUS_TERMS = 24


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
        for column in status_candidates:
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
