"""Open-vocabulary business-concept discovery boundary.

This module deliberately contains no business taxonomy, role dictionary, or
concept-to-column mapping. It exposes database-derived structural evidence to
the assistant, while the requested concept must be inferred from the current
question and the profiled database evidence, then independently validated.
"""
from collections import defaultdict


def discover_business_concepts(profile, snapshot=None, candidate_ids=None):
    """Return no pre-labelled business concepts; preserve generic evidence only."""
    profile = profile if isinstance(profile, dict) else {}
    allowed = ({str(value) for value in candidate_ids}
               if candidate_ids is not None else None)
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    data_relationships = (profile.get("data_relationships") or {}).get(
        "relationships", []
    )
    degree = defaultdict(int)
    for link in data_relationships:
        if not isinstance(link, dict):
            continue
        left = str(link.get("from_table_id") or "")
        right = str(link.get("to_table_id") or "")
        if left:
            degree[left] += 1
        if right:
            degree[right] += 1

    table_evidence = []
    for table in tables:
        table_id = str(table.get("table_id") or "")
        if not table_id or (allowed is not None and table_id not in allowed):
            continue
        columns = [item for item in table.get("columns", []) if isinstance(item, dict)]
        type_counts = defaultdict(int)
        for column in columns:
            data_type = str(column.get("data_type") or "").casefold()
            type_counts[data_type or "unknown"] += 1
        table_evidence.append({
            "table_id": table_id,
            "schema": table.get("schema"),
            "table": table.get("table"),
            "sampled_rows": int(table.get("sampled_rows") or 0),
            "approximate_row_count": table.get("approximate_row_count"),
            "profiled_column_count": len(columns),
            "data_type_distribution": dict(sorted(type_counts.items())),
            "sampled_relationship_degree": degree.get(table_id, 0),
            "column_profiles": [
                {
                    "column": column.get("column"),
                    "data_type": column.get("data_type"),
                    "sample_non_null_count": column.get("sample_non_null_count"),
                    "sample_null_ratio": column.get("sample_null_ratio"),
                    "sample_distinct_count": column.get("sample_distinct_count"),
                    "sample_distinct_ratio": column.get("sample_distinct_ratio"),
                    "sample_min": column.get("sample_min"),
                    "sample_max": column.get("sample_max"),
                    "sample_mean": column.get("sample_mean"),
                    "sample_min_length": column.get("sample_min_length"),
                    "sample_max_length": column.get("sample_max_length"),
                    "sample_value_kinds": column.get("sample_value_kinds", {}),
                    "sample_value_shape": (
                        column.get("sample_value_semantics") or {}
                    ).get("value_shape", {}),
                }
                for column in columns
            ],
            "validated": False,
        })

    from app.analysis.document_lifecycle import discover_document_lifecycle
    lifecycle = discover_document_lifecycle(profile, snapshot)
    return {
        "method": "open_vocabulary_database_profile_evidence_v3",
        "hypotheses": [],
        "concepts": {},
        "table_profile_evidence": table_evidence,
        "header_detail_candidates": [],
        "document_lifecycle": lifecycle,
        "hypothesis_count": 0,
        "validated_concept_count": 0,
        "raw_values_disclosed": False,
        "limitations": [
            "No business concept is assigned from a predefined vocabulary or object-name mapping.",
            "The language model must infer open-vocabulary meaning from the user's question and database-derived evidence.",
            "Structural and statistical patterns alone cannot prove a business meaning; live read-only validation is required.",
        ],
    }
