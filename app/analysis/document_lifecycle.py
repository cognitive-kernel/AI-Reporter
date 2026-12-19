"""Conservative document-lifecycle candidate discovery from catalog evidence.

The module deliberately does not infer actual state transitions from column names.
It identifies where read-only value inspection and application-rule validation are
required, and labels every result as an unverified hypothesis.
"""


def discover_document_lifecycle(profile, snapshot=None):
    """Find document-like tables with status/date evidence and their FK neighbors."""
    profile = profile if isinstance(profile, dict) else {}
    catalog = (snapshot or {}).get("catalog", {})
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
            "schema": fk.get("referenced_schema"),
            "table": fk.get("referenced_table"),
            "foreign_key": fk.get("foreign_key_name"),
        })
        fk_by_table.setdefault(referenced, []).append({
            "direction": "referenced_by",
            "schema": fk.get("parent_schema"),
            "table": fk.get("parent_table"),
            "foreign_key": fk.get("foreign_key_name"),
        })

    candidates = []
    for table in profile.get("tables", []):
        if not isinstance(table, dict):
            continue
        columns = table.get("columns", [])
        document_columns = [
            column for column in columns
            if "document" in column.get("semantic_roles", [])
        ]
        status_columns = [
            column for column in columns
            if "status" in column.get("semantic_roles", [])
        ]
        observed_status_semantics = []
        for column in status_columns:
            semantics = column.get("sample_value_semantics")
            if not isinstance(semantics, dict):
                continue
            concepts = sorted({
                str(value) for value in semantics.get("concepts", [])
                if str(value).strip()
            })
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
        date_columns = [
            column for column in columns
            if "date" in column.get("semantic_roles", [])
        ]
        if not document_columns or not status_columns:
            continue

        schema = str(table.get("schema") or "")
        name = str(table.get("table") or "")
        neighbors = fk_by_table.get((schema.casefold(), name.casefold()), [])
        candidates.append({
            "table_id": str(table.get("table_id") or ""),
            "schema": schema,
            "table": name,
            "status_columns": [item.get("column") for item in status_columns],
            "document_columns": [item.get("column") for item in document_columns],
            "date_columns": [item.get("column") for item in date_columns],
            "observed_status_semantics": observed_status_semantics,
            "foreign_key_neighbors": neighbors,
            "evidence": [
                "document_semantic_column_role",
                "status_semantic_column_role",
                *(["sampled_allowlisted_status_value_semantics"]
                  if observed_status_semantics else []),
                *(["date_semantic_column_role"] if date_columns else []),
                *(["catalog_foreign_key_neighbors"] if neighbors else []),
            ],
            "validated": False,
            "required_validation": [
                "read_only_distinct_status_values",
                "read_only_status_frequency",
                "document_date_and_transition_order",
                "application_rules_or_user_confirmed_examples",
            ],
            "limitations": [
                "Column roles do not establish the meaning or order of states.",
                "No state transition is asserted without observed values and business rules.",
            ],
        })

    return {
        "method": "document_lifecycle_metadata_candidates_v1",
        "candidates": candidates,
        "candidate_count": len(candidates),
        "validated_transition_count": 0,
    }
