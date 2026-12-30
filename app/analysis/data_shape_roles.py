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


def _finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _column_shape_candidates(column, sampled_rows, sample_covers_estimated_table=False):
    """Derive generic column roles from bounded statistics, never object names."""
    enough_rows = sampled_rows >= 5 or sample_covers_estimated_table
    data_type = str(column.get("data_type") or "").casefold()
    nonnull = _finite_number(column.get("sample_non_null_count")) or 0
    complete_nonnull_sample = sample_covers_estimated_table and nonnull == sampled_rows
    distinct = _finite_number(column.get("sample_distinct_count")) or 0
    ratio = _finite_number(column.get("sample_distinct_ratio"))
    null_ratio = _finite_number(column.get("sample_null_ratio"))
    kinds = column.get("sample_value_kinds") or {}
    value_kinds = set(kinds) if isinstance(kinds, dict) else set()
    roles = []

    if enough_rows and (nonnull >= 5 or complete_nonnull_sample) and ratio is not None and ratio >= 0.95:
        roles.append({
            "role": "candidate_key_or_identifier",
            "confidence": "medium" if ratio >= 0.99 else "low",
            "evidence": {"sample_distinct_ratio": ratio, "sample_non_null_count": int(nonnull)},
        })
    if (enough_rows and distinct >= 2 and distinct <= 50
            and ratio is not None and ratio <= 0.5):
        roles.append({
            "role": "categorical_attribute_candidate",
            "confidence": "low",
            "evidence": {"sample_distinct_count": int(distinct), "sample_distinct_ratio": ratio},
        })
    if data_type in NUMERIC_TYPES and distinct >= 3 and ratio is not None and ratio > 0.1:
        roles.append({
            "role": "quantitative_measure_candidate",
            "confidence": "low",
            "evidence": {
                key: column.get(key) for key in ("sample_min", "sample_max", "sample_mean")
                if column.get(key) is not None
            },
        })
    if data_type in DATE_TYPES or value_kinds.intersection({"date", "date_like", "datetime"}):
        roles.append({
            "role": "temporal_attribute_candidate",
            "confidence": "medium" if data_type in DATE_TYPES else "low",
            "evidence": {"declared_type": data_type or None, "sample_value_kinds": sorted(value_kinds)},
        })
    if null_ratio is not None and null_ratio >= 0.3:
        roles.append({
            "role": "high_null_rate_quality_warning",
            "confidence": "medium",
            "evidence": {"sample_null_ratio": null_ratio},
        })
    if enough_rows and (nonnull >= 5 or complete_nonnull_sample) and distinct <= 1:
        roles.append({
            "role": "constant_or_near_constant_candidate",
            "confidence": "medium",
            "evidence": {"sample_distinct_count": int(distinct), "sample_non_null_count": int(nonnull)},
        })
    return roles


def _derive_table_shape(table):
    """Return a name-independent structural summary from column-level profiles."""
    columns = [item for item in table.get("columns", []) if isinstance(item, dict)]
    sampled_rows = int(table.get("deep_sampled_rows") or table.get("sampled_rows") or 0)
    row_estimate = _finite_number(table.get("approximate_row_count"))
    sample_covers_estimated_table = bool(
        sampled_rows > 0 and row_estimate is not None
        and row_estimate > 0 and sampled_rows >= row_estimate
    )
    enough_rows = sampled_rows >= 5 or sample_covers_estimated_table
    role_counts = defaultdict(int)
    column_roles = []
    for column in columns:
        roles = _column_shape_candidates(column, sampled_rows, sample_covers_estimated_table)
        for role in roles:
            role_counts[role["role"]] += 1
        if roles:
            column_roles.append({
                "column": column.get("column"),
                "roles": roles,
            })

    temporal = role_counts["temporal_attribute_candidate"]
    measures = role_counts["quantitative_measure_candidate"]
    categories = role_counts["categorical_attribute_candidate"]
    keys = role_counts["candidate_key_or_identifier"]
    candidates = []
    if enough_rows and temporal and measures >= 2 and categories:
        candidates.append({
            "role": "fact_or_event_record_candidate",
            "confidence": "low",
            "evidence": {
                "temporal_column_candidates": temporal,
                "measure_column_candidates": measures,
                "categorical_column_candidates": categories,
            },
        })
    if enough_rows and keys and categories and measures == 0:
        candidates.append({
            "role": "reference_or_lookup_structure_candidate",
            "confidence": "low",
            "evidence": {
                "key_column_candidates": keys,
                "attribute_column_candidates": categories,
            },
        })
    return {
        "table_id": str(table.get("table_id") or ""),
        "schema": table.get("schema"),
        "table": table.get("table"),
        "sampled_rows": sampled_rows,
        "approximate_row_count": table.get("approximate_row_count"),
        "column_role_candidates": column_roles,
        "table_role_candidates": candidates,
        "evidence_scope": (
            "sample_matches_catalog_row_estimate"
            if sample_covers_estimated_table else "bounded_profile_sample"
        ),
        "validated": False,
    }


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

    table_shapes = [
        _derive_table_shape(table)
        for table in profile.get("tables", [])
        if isinstance(table, dict)
        and (allowed is None or str(table.get("table_id") or "") in allowed)
    ]

    # Use only independently validated data relationships for cross-table roles.
    # This layer is name-independent and emits structural candidates, never
    # business-domain facts.
    table_by_id = {
        str(item.get("table_id") or ""): item
        for item in table_shapes if item.get("table_id")
    }
    validated_edges = []
    for edge in relationships:
        if not isinstance(edge, dict):
            continue
        if not (
            edge.get("verified") is True
            or edge.get("validation_status") == "validated_full_scope_read_only_join"
        ):
            continue
        left_id = str(edge.get("from_table_id") or "")
        right_id = str(edge.get("to_table_id") or "")
        if left_id in table_by_id and right_id in table_by_id and left_id != right_id:
            validated_edges.append((left_id, right_id))
    neighbors = defaultdict(set)
    for left_id, right_id in validated_edges:
        neighbors[left_id].add(right_id)
        neighbors[right_id].add(left_id)

    for table_id, shape in table_by_id.items():
        roles = shape.get("table_role_candidates") or []
        columns = shape.get("column_role_candidates") or []
        role_names = {
            role.get("role")
            for column in columns
            for role in (column.get("roles") or [])
            if isinstance(role, dict)
        }
        quantitative_count = sum(
            "quantitative_measure_candidate" in {
                role.get("role") for role in (column.get("roles") or [])
                if isinstance(role, dict)
            }
            for column in columns
        )
        categorical_count = sum(
            "categorical_attribute_candidate" in {
                role.get("role") for role in (column.get("roles") or [])
                if isinstance(role, dict)
            }
            for column in columns
        )
        temporal_count = sum(
            "temporal_attribute_candidate" in {
                role.get("role") for role in (column.get("roles") or [])
                if isinstance(role, dict)
            }
            for column in columns
        )
        key_count = sum(
            "candidate_key_or_identifier" in {
                role.get("role") for role in (column.get("roles") or [])
                if isinstance(role, dict)
            }
            for column in columns
        )
        degree = len(neighbors.get(table_id, set()))
        inferred_role = None
        if degree >= 2 and temporal_count >= 1 and key_count >= 1:
            inferred_role = "connected_entity_event_header_candidate"
        elif degree == 1 and quantitative_count >= 1 and categorical_count >= 1:
            inferred_role = "signed_or_categorized_detail_candidate"
        elif degree == 1 and quantitative_count == 0 and categorical_count >= 2:
            inferred_role = "state_or_status_detail_candidate"
        elif degree == 1 and quantitative_count >= 1 and categorical_count == 0:
            inferred_role = "numeric_adjustment_detail_candidate"
        if inferred_role and inferred_role not in {item.get("role") for item in roles}:
            roles.append({
                "role": inferred_role,
                "confidence": "low",
                "evidence": {
                    "validated_relationship_degree": degree,
                    "quantitative_measure_column_count": quantitative_count,
                    "categorical_attribute_column_count": categorical_count,
                    "temporal_attribute_column_count": temporal_count,
                    "candidate_key_column_count": key_count,
                    "relationship_validation_required": True,
                },
                "validated": False,
                "limitations": [
                    "This is a structural role inferred from validated relationship topology and sampled column shapes.",
                    "It does not establish a business domain or the correctness of individual records.",
                ],
            })
            shape["table_role_candidates"] = roles
    column_role_count = sum(
        len(item.get("column_role_candidates") or []) for item in table_shapes
    )
    table_role_count = sum(
        len(item.get("table_role_candidates") or []) for item in table_shapes
    )
    return {
        "method": "name_independent_profiled_data_shape_v3_catalog_coverage_aware",
        "hypotheses": hypotheses,
        "hypothesis_count": len(hypotheses),
        "table_shapes": table_shapes,
        "table_shape_count": len(table_shapes),
        "column_role_candidate_count": column_role_count,
        "table_role_candidate_count": table_role_count,
        "validated_count": 0,
        "raw_values_disclosed": False,
        "limitations": [
            "All role assignments are structural hypotheses derived from bounded samples.",
            "A candidate key is not a declared or globally unique key until checked over the full table.",
            "A quantitative column is not automatically money, quantity, balance, or another business measure.",
            "A fact/event or lookup shape does not establish the business domain.",
        ],
    }
