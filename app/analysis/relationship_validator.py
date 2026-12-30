"""Read-only validation of probable joins discovered from sampled values."""


def _quote(identifier):
    value = str(identifier or "")
    if not value or any(char in value for char in "\x00\r\n"):
        raise ValueError("Invalid catalog identifier")
    return "[" + value.replace("]", "]]") + "]"


def _catalog_identities(snapshot):
    catalog = (snapshot or {}).get("catalog", {})
    tables = {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("table_name") or "").casefold())
        for item in catalog.get("table_details", [])
    }
    columns = {
        (str(item.get("schema_name") or "").casefold(),
         str(item.get("object_name") or "").casefold(),
         str(item.get("column_name") or "").casefold())
        for item in catalog.get("columns", [])
    }
    return tables, columns


def _count_sample_matches(cursor, source, target, values):
    schema, table, column = source["schema"], source["table"], source["column"]
    target_schema, target_table, target_column = (
        target["schema"], target["table"], target["column"]
    )
    placeholders = ", ".join("?" for _ in values)
    sql = (
        "SELECT COUNT_BIG(DISTINCT L." + _quote(column) + ") "
        "FROM " + _quote(schema) + "." + _quote(table) + " AS L "
        "WHERE L." + _quote(column) + " IN (" + placeholders + ") "
        "AND EXISTS (SELECT 1 FROM " + _quote(target_schema) + "."
        + _quote(target_table) + " AS R WHERE R." + _quote(target_column)
        + " = L." + _quote(column) + ")"
    )
    cursor.execute(sql, tuple(values))
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("Relationship validation returned no result")
    return int(row[0] or 0)


def _sample_values(item):
    raw_values = item.get("raw_values") or {}
    signatures = sorted(set(item.get("values") or ()))
    return [raw_values[key] for key in signatures if key in raw_values]


def _measure_join_cardinality(cursor, source, target, values):
    """Measure sampled join row multiplication without returning raw values."""
    source_column = source["column"]
    target_column = target["column"]
    placeholders = ", ".join("?" for _ in values)
    target_counts = (
        "SELECT " + _quote(target_column) + " AS [join_value], "
        "COUNT_BIG(*) AS [target_rows] FROM "
        + _quote(target["schema"]) + "." + _quote(target["table"])
        + " WHERE " + _quote(target_column) + " IN (" + placeholders + ")"
        + " GROUP BY " + _quote(target_column)
    )
    source_counts = (
        "SELECT " + _quote(source_column) + " AS [join_value], "
        + "COUNT_BIG(*) AS [source_rows] FROM "
        + _quote(source["schema"]) + "." + _quote(source["table"])
        + " WHERE " + _quote(source_column) + " IN (" + placeholders + ")"
        + " GROUP BY " + _quote(source_column)
    )
    sql = (
        "SELECT COUNT_BIG(*) AS [matched_row_pairs], "
        "COUNT_BIG(DISTINCT L." + _quote(source_column) + ") AS [source_values], "
        "COUNT_BIG(DISTINCT R.[join_value]) AS [target_values], "
        "MAX(R.[target_rows]) AS [max_target_rows_per_value], "
        "MAX(S.[source_rows]) AS [max_source_rows_per_value] "
        "FROM " + _quote(source["schema"]) + "." + _quote(source["table"])
        + " AS L INNER JOIN (" + target_counts + ") AS R ON R.[join_value] = L."
        + _quote(source_column)
        + " INNER JOIN (" + source_counts + ") AS S ON S.[join_value] = L."
        + _quote(source_column) + " WHERE L." + _quote(source_column)
        + " IN (" + placeholders + ")"
    )
    cursor.execute(sql, tuple(values) + tuple(values) + tuple(values))
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("Join cardinality validation returned no result")
    return {
        "matched_row_pairs": int(row[0] or 0),
        "source_distinct_values": int(row[1] or 0),
        "target_distinct_values": int(row[2] or 0),
        "max_target_rows_per_value": int(row[3] or 0),
        "max_source_rows_per_value": int(row[4] or 0),
    }


def validate_sample_value_relationships(
    connection, sampled_columns, relationship_evidence, snapshot,
    timeout=5, max_relationships=10, min_matches=3, max_values_per_query=50,
    min_sample_coverage=0.8,
):
    """Validate all sampled distinct values in both directions with read-only joins.

    Unlike discovery, validation does not restrict queries to values already
    shared by both samples. This exposes sampled orphan values and measures
    directional coverage. Sample values are bound parameters and never returned.
    """
    if (timeout < 1 or max_relationships < 1 or min_matches < 1
            or max_values_per_query < 1 or not 0 < min_sample_coverage <= 1):
        raise ValueError("Validation limits and coverage threshold must be positive")

    table_identities, catalog_columns = _catalog_identities(snapshot)
    sampled = {
        (str(item.get("table_id")), str(item.get("column"))): item
        for item in sampled_columns or []
    }
    relationships = []
    attempted = 0
    sample_validated = 0
    connection.timeout = timeout
    cursor = None
    try:
        for index, link in enumerate(
            (relationship_evidence or {}).get("relationships", [])
        ):
            result = dict(link)
            result["verified"] = False
            if index >= max_relationships:
                result["validation_status"] = "not_attempted_limit"
                relationships.append(result)
                continue

            left_ref, right_ref = link.get("from_table") or {}, link.get("to_table") or {}
            left = sampled.get((str(link.get("from_table_id")), str(left_ref.get("column"))))
            right = sampled.get((str(link.get("to_table_id")), str(right_ref.get("column"))))
            if not left or not right:
                result["validation_status"] = "not_attempted_sample_missing"
                relationships.append(result)
                continue

            left_identity = (str(left.get("schema") or ""), str(left.get("table") or ""))
            right_identity = (str(right.get("schema") or ""), str(right.get("table") or ""))
            left_column = str(left.get("column") or "")
            right_column = str(right.get("column") or "")
            identities_valid = (
                (left_identity[0].casefold(), left_identity[1].casefold()) in table_identities
                and (right_identity[0].casefold(), right_identity[1].casefold()) in table_identities
                and (left_identity[0].casefold(), left_identity[1].casefold(),
                     left_column.casefold()) in catalog_columns
                and (right_identity[0].casefold(), right_identity[1].casefold(),
                     right_column.casefold()) in catalog_columns
            )
            if not identities_valid:
                result["validation_status"] = "rejected_catalog_identity"
                relationships.append(result)
                continue

            left_values = _sample_values(left)
            right_values = _sample_values(right)
            if len(left_values) < min_matches or len(right_values) < min_matches:
                result["validation_status"] = "not_attempted_insufficient_sample"
                relationships.append(result)
                continue
            if (len(left_values) > max_values_per_query
                    or len(right_values) > max_values_per_query):
                result["validation_status"] = "not_attempted_value_limit"
                relationships.append(result)
                continue

            try:
                if cursor is None:
                    cursor = connection.cursor()
                left_source = {**left, "column": left_column}
                right_source = {**right, "column": right_column}
                left_to_right = _count_sample_matches(
                    cursor, left_source, right_source, left_values
                )
                right_to_left = _count_sample_matches(
                    cursor, right_source, left_source, right_values
                )
                cardinality = _measure_join_cardinality(
                    cursor, left_source, right_source, left_values
                )
                attempted += 1
                left_coverage = min(1.0, left_to_right / len(left_values))
                right_coverage = min(1.0, right_to_left / len(right_values))
                left_orphans = max(0, len(left_values) - left_to_right)
                right_orphans = max(0, len(right_values) - right_to_left)
                result["validation"] = {
                    "left_to_right_matches": left_to_right,
                    "right_to_left_matches": right_to_left,
                    "left_sample_distinct_count": len(left_values),
                    "right_sample_distinct_count": len(right_values),
                    "left_to_right_sample_coverage": round(left_coverage, 4),
                    "right_to_left_sample_coverage": round(right_coverage, 4),
                    "left_to_right_orphan_count": left_orphans,
                    "right_to_left_orphan_count": right_orphans,
                    "minimum_matches_required": min_matches,
                    "minimum_sample_coverage_required": min_sample_coverage,
                    "queries_executed": 3,
                    "join_cardinality": cardinality,
                    "target_row_multiplication_detected": (
                        cardinality["max_target_rows_per_value"] > 1
                    ),
                    "source_row_multiplication_detected": (
                        cardinality["max_source_rows_per_value"] > 1
                    ),
                    "sampled_join_shape": (
                        "many_to_many"
                        if (cardinality["max_target_rows_per_value"] > 1
                            and cardinality["max_source_rows_per_value"] > 1)
                        else "one_to_many"
                        if cardinality["max_target_rows_per_value"] > 1
                        else "many_to_one"
                        if cardinality["max_source_rows_per_value"] > 1
                        else "one_to_one_or_unobserved"
                    ),
                    "cardinality_scope": "sampled_source_values_only",
                }
                if (left_to_right >= min_matches and right_to_left >= min_matches
                        and left_coverage >= min_sample_coverage
                        and right_coverage >= min_sample_coverage):
                    if int(link.get("max_shared_value_fanout") or 0) > 2:
                        result["validation_status"] = "ambiguous_shared_value_fanout"
                        result["validation_ambiguity"] = (
                            "The same sampled values occur in more than two columns; "
                            "the join predicate matches but the relationship is ambiguous."
                        )
                    else:
                        # These SQL checks cover sampled values only. They
                        # corroborate a candidate but cannot prove a full-table
                        # relationship or justify a "verified" flag.
                        result["verified"] = False
                        result["sample_validation_passed"] = True
                        result["validation_scope"] = "sampled_values_only"
                        result["validation_status"] = "sample_validated_read_only_join"
                        sample_validated += 1
                else:
                    result["validation_status"] = "probable_only_live_join_not_confirmed"
            except Exception as exc:
                result["validation_status"] = "query_failed"
                result["validation_error_type"] = type(exc).__name__
            from app.analysis.hypothesis_confidence import assess_relationship_hypothesis
            result.update(assess_relationship_hypothesis(result))
            relationships.append(result)
    finally:
        if cursor is not None:
            cursor.close()

    return {
        **(relationship_evidence or {}),
        "relationships": relationships,
        "validation_attempted_count": attempted,
        "sample_validated_relationship_count": sample_validated,
        "validated_relationship_count": 0,
        "validation_truncated": any(
            item.get("validation_status") in {
                "not_attempted_limit", "not_attempted_value_limit"
            }
            for item in relationships
        ),
        "method": "sample_overlap_with_bidirectional_sample_only_validation_v3",
        "raw_values_disclosed": False,
    }


def build_static_sql_join_hypotheses(module_analysis, table_identity_map, sampled_columns):
    """Convert parsed, local-database SQL JOIN lineage into bounded live-test candidates."""
    table_ids = {
        (str(item.get("schema") or "").casefold(),
         str(item.get("table") or "").casefold()): str(table_id)
        for table_id, item in (table_identity_map or {}).items()
        if isinstance(item, dict) and item.get("schema") and item.get("table")
    }
    sampled_items = [item for item in sampled_columns or [] if isinstance(item, dict)]
    sampled = {
        (str(item.get("table_id") or ""), str(item.get("column") or "").casefold()): item
        for item in sampled_items
    }
    value_columns = {}
    for item in sampled_items:
        column_identity = (
            str(item.get("table_id") or ""),
            str(item.get("column") or "").casefold(),
        )
        for signature in item.get("values") or ():
            value_columns.setdefault(str(signature), set()).add(column_identity)
    results, seen = [], set()
    for module in (module_analysis or {}).get("modules", []):
        if not isinstance(module, dict) or module.get("parse_status") != "parsed":
            continue
        for join in module.get("join_evidence", []):
            if not isinstance(join, dict):
                continue
            for pair in join.get("equality_pairs", []):
                if not isinstance(pair, dict):
                    continue
                left, right = pair.get("left") or {}, pair.get("right") or {}
                if left.get("source_database") or right.get("source_database"):
                    continue
                left_id = table_ids.get((
                    str(left.get("source_schema") or "").casefold(),
                    str(left.get("source_name") or "").casefold(),
                ))
                right_id = table_ids.get((
                    str(right.get("source_schema") or "").casefold(),
                    str(right.get("source_name") or "").casefold(),
                ))
                left_column = str(left.get("column") or "")
                right_column = str(right.get("column") or "")
                left_sample = sampled.get((left_id or "", left_column.casefold()))
                right_sample = sampled.get((right_id or "", right_column.casefold()))
                if not left_id or not right_id or left_id == right_id or not left_sample or not right_sample:
                    continue
                identity = tuple(sorted((
                    (left_id, left_column.casefold()),
                    (right_id, right_column.casefold()),
                )))
                if identity in seen:
                    continue
                seen.add(identity)
                shared_values = set(left_sample.get("values") or ()) & set(
                    right_sample.get("values") or ()
                )
                max_shared_fanout = max(
                    (len(value_columns.get(str(value), ())) for value in shared_values),
                    default=0,
                )
                results.append({
                    "from_table_id": left_id,
                    "to_table_id": right_id,
                    "from_table": {
                        "schema": left_sample.get("schema"),
                        "table": left_sample.get("table"),
                        "column": left_column,
                        "data_type": left_sample.get("data_type"),
                    },
                    "to_table": {
                        "schema": right_sample.get("schema"),
                        "table": right_sample.get("table"),
                        "column": right_column,
                        "data_type": right_sample.get("data_type"),
                    },
                    "evidence_type": "static_sql_join",
                    "verified": False,
                    "confidence": "structural",
                    "validation_status": "static_sql_join_pending_live_validation",
                    "max_shared_value_fanout": max_shared_fanout,
                    "static_sql_join_evidence": {
                        "module_schema": module.get("schema"),
                        "module_name": module.get("name"),
                        "join_type": join.get("join_type"),
                        "select_id": join.get("select_id"),
                    },
                })
    return results
