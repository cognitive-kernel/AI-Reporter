"""Name-independent structural role hypotheses from sampled data shape.

This module deliberately emits generic structural roles (not sales/purchase claims).
It uses only profiled data types, sample coverage and discovered relationship topology.
"""
from collections import defaultdict


DATE_TYPES = {
    "date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time",
}
NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}
TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}


def discover_data_shape_roles(profile, candidate_ids=None):
    """Infer conservative table-shape candidates without reading object names.

    A transaction-like shape is only a generic structural hypothesis. It is not
    labeled as sales, purchasing, inventory or finance without further evidence.
    """
    profile = profile if isinstance(profile, dict) else {}
    allowed = ({str(value) for value in candidate_ids}
               if candidate_ids is not None else None)
    links_by_table = defaultdict(list)
    relationships = (profile.get("data_relationships") or {}).get(
        "relationships", []
    )
    for link in relationships:
        if not isinstance(link, dict):
            continue
        left = str(link.get("from_table_id") or "")
        right = str(link.get("to_table_id") or "")
        if left:
            links_by_table[left].append({
                "related_table_id": right,
                "endpoint": "from",
                "evidence_type": link.get("evidence_type"),
                "verified": bool(link.get("verified")),
                "shared_distinct_value_count": int(
                    link.get("shared_distinct_value_count") or 0
                ),
            })
        if right:
            links_by_table[right].append({
                "related_table_id": left,
                "endpoint": "to",
                "evidence_type": link.get("evidence_type"),
                "verified": bool(link.get("verified")),
                "shared_distinct_value_count": int(
                    link.get("shared_distinct_value_count") or 0
                ),
            })

    hypotheses = []
    for table in profile.get("tables", []):
        if not isinstance(table, dict):
            continue
        table_id = str(table.get("table_id") or "")
        if not table_id or (allowed is not None and table_id not in allowed):
            continue
        columns = [item for item in table.get("columns", [])
                   if isinstance(item, dict)]
        date_columns = [
            item for item in columns
            if str(item.get("data_type") or "").casefold() in DATE_TYPES
        ]
        numeric_columns = [
            item for item in columns
            if str(item.get("data_type") or "").casefold() in NUMERIC_TYPES
        ]
        text_columns = [
            item for item in columns
            if str(item.get("data_type") or "").casefold() in TEXT_TYPES
        ]
        links = links_by_table.get(table_id, [])
        sampled_rows = int(table.get("sampled_rows") or 0)

        # Require both a temporal and a quantitative signal plus an independently
        # discovered cross-table link. Names and semantic column labels are unused.
        if date_columns and numeric_columns and links and sampled_rows >= 3:
            hypotheses.append({
                "table_id": table_id,
                "schema": table.get("schema"),
                "table": table.get("table"),
                "role": "transactional_record_candidate",
                "confidence": "low",
                "evidence": [
                    {
                        "kind": "sampled_type_shape",
                        "date_column_count": len(date_columns),
                        "numeric_column_count": len(numeric_columns),
                        "text_column_count": len(text_columns),
                    },
                    {
                        "kind": "sampled_relationship_topology",
                        "relationship_count": len(links),
                        "related_table_ids": sorted({
                            item["related_table_id"] for item in links
                            if item["related_table_id"]
                        }),
                        "all_relationships_verified": all(
                            item["verified"] for item in links
                        ),
                    },
                    {
                        "kind": "bounded_sample_coverage",
                        "sampled_rows": sampled_rows,
                        "approximate_row_count": table.get(
                            "approximate_row_count"
                        ),
                    },
                ],
                "validated": False,
                "limitations": [
                    "Generic transaction-like structure only; business domain is unknown.",
                    "Sampled relationships remain probabilistic unless independently validated.",
                    "Sales, purchase, inventory and finance cannot be distinguished from this shape alone.",
                ],
            })

    from app.analysis.evidence_confidence import assess_evidence_confidence

    for item in hypotheses:
        sampled_rows = next(
            (int(table.get("sampled_rows") or 0)
             for table in profile.get("tables", [])
             if str(table.get("table_id") or "") == item["table_id"]),
            0,
        )
        assessment = assess_evidence_confidence(
            item.get("evidence"), sampled_rows=sampled_rows,
            validated=bool(item.get("validated")),
        )
        item["confidence"] = assessment["level"]
        item["confidence_score"] = assessment["score"]
        item["confidence_assessment"] = assessment

    return {
        "method": "name_independent_sampled_data_shape_v1",
        "hypotheses": hypotheses,
        "hypothesis_count": len(hypotheses),
        "validated_count": 0,
        "raw_values_disclosed": False,
    }
