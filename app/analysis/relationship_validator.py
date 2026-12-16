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


def validate_sample_value_relationships(
    connection, sampled_columns, relationship_evidence, snapshot,
    timeout=5, max_relationships=10, min_matches=3, max_values_per_query=50,
):
    """Validate sampled overlap against both live tables using parameterized SELECTs.

    Sample values are used only as bound parameters. They are never returned,
    interpolated into SQL text, persisted, or sent to the language model.
    """
    if timeout < 1 or max_relationships < 1 or min_matches < 1:
        raise ValueError("Validation limits must be positive")

    table_identities, catalog_columns = _catalog_identities(snapshot)
    sampled = {
        (str(item.get("table_id")), str(item.get("column"))): item
        for item in sampled_columns or []
    }
    relationships = []
    attempted = 0
    validated = 0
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

            shared = sorted(set(left.get("values") or ()) & set(right.get("values") or ()))
            left_raw = left.get("raw_values") or {}
            right_raw = right.get("raw_values") or {}
            left_values = [left_raw[value] for value in shared if value in left_raw]
            right_values = [right_raw[value] for value in shared if value in right_raw]
            limit = max(1, min(int(max_values_per_query), 2000))
            left_values, right_values = left_values[:limit], right_values[:limit]
            if len(left_values) < min_matches or len(right_values) < min_matches:
                result["validation_status"] = "not_attempted_insufficient_sample"
                relationships.append(result)
                continue

            try:
                if cursor is None:
                    cursor = connection.cursor()
                cursor.timeout = timeout
                left_source = {**left, "column": left_column}
                right_source = {**right, "column": right_column}
                left_to_right = _count_sample_matches(
                    cursor, left_source, right_source, left_values
                )
                right_to_left = _count_sample_matches(
                    cursor, right_source, left_source, right_values
                )
                attempted += 1
                result["validation"] = {
                    "left_to_right_matches": left_to_right,
                    "right_to_left_matches": right_to_left,
                    "minimum_matches_required": min_matches,
                    "queries_executed": 2,
                }
                if left_to_right >= min_matches and right_to_left >= min_matches:
                    result["verified"] = True
                    result["confidence"] = "high"
                    result["validation_status"] = "validated_read_only_join"
                    validated += 1
                else:
                    result["validation_status"] = "probable_only_live_join_not_confirmed"
            except Exception as exc:
                result["validation_status"] = "query_failed"
                result["validation_error_type"] = type(exc).__name__
            relationships.append(result)
    finally:
        if cursor is not None:
            cursor.close()

    return {
        **(relationship_evidence or {}),
        "relationships": relationships,
        "validation_attempted_count": attempted,
        "validated_relationship_count": validated,
        "validation_truncated": any(
            item.get("validation_status") == "not_attempted_limit"
            for item in relationships
        ),
        "method": "sample_overlap_with_parameterized_read_only_join_validation_v1",
        "raw_values_disclosed": False,
    }
