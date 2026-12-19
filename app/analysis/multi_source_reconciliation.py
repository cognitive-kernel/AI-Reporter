"""Fail-closed semantic reconciliation for SQL Server multi-source reports.

Model-generated descriptions are candidates, never approval. Cross-source numeric
aggregation requires explicit user-confirmed mappings, compatible units/grain,
complete per-source SQL aggregates, and an explicit disjoint-source attestation.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import unicodedata

import sqlglot
from sqlglot import exp


DESCRIPTOR_FIELDS = ("unit", "currency", "scale", "time_grain", "measure_grain")


def _descriptor(dictionary, field):
    value = dictionary.get(field)
    if not isinstance(value, dict):
        return None
    label = str(value.get("value") or "").strip().casefold()
    if not label or value.get("validated") is not True:
        return None
    return label


def reconcile_source_semantics(results):
    """Assess whether successful source results are safe to compare numerically."""
    successful = [
        item for item in (results or [])
        if isinstance(item, dict) and item.get("status") == "success"
    ]
    if len(successful) < 2:
        return {
            "status": "insufficient_sources",
            "aggregation_allowed": False,
            "comparable_source_count": 0,
            "required_source_count": 2,
            "reason": "At least two successful source results are required.",
            "dimensions": {},
        }

    dictionaries = []
    for item in successful:
        result = item.get("result")
        dictionary = result.get("semantic_dictionary") if isinstance(result, dict) else None
        dictionaries.append(dictionary if isinstance(dictionary, dict) else {})

    dimensions = {}
    compatible = True
    for field in DESCRIPTOR_FIELDS:
        values = [_descriptor(item, field) for item in dictionaries]
        present = [value for value in values if value is not None]
        if len(present) != len(successful):
            dimensions[field] = {
                "status": "unverified",
                "validated_source_count": len(present),
                "source_count": len(successful),
            }
            compatible = False
        elif len(set(present)) != 1:
            dimensions[field] = {
                "status": "mismatch",
                "distinct_values": sorted(set(present)),
                "source_count": len(successful),
            }
            compatible = False
        else:
            dimensions[field] = {
                "status": "matched",
                "value": present[0],
                "source_count": len(successful),
            }

    return {
        "status": "compatible" if compatible else "requires_validation",
        "aggregation_allowed": compatible,
        "comparable_source_count": len(successful) if compatible else 0,
        "source_count": len(successful),
        "dimensions": dimensions,
        "reason": (
            "All required semantic descriptors are independently validated and match."
            if compatible else
            "Numeric aggregation is blocked until unit, currency, scale, time grain, "
            "and measure grain are independently validated and consistent in every source."
        ),
        "method": "validated_semantic_descriptor_exact_match_v1",
        "model_claims_are_evidence": False,
    }


def _normalise_descriptor(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _decimal_value(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError("The mapped measure contains a non-numeric value.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("The mapped measure contains an invalid numeric value.") from exc
    if not number.is_finite():
        raise ValueError("The mapped measure contains a non-finite numeric value.")
    return number


def _dimension_value(value):
    if value is None:
        return None, "null:"
    if isinstance(value, datetime):
        return value.isoformat(), "datetime:" + value.isoformat()
    if isinstance(value, date):
        return value.isoformat(), "date:" + value.isoformat()
    if isinstance(value, bool):
        return value, "boolean:" + str(value).lower()
    if isinstance(value, (int, float, Decimal)):
        number = _decimal_value(value).normalize()
        formatted = format(number, "f")
        return formatted, "number:" + formatted
    if isinstance(value, str):
        display = unicodedata.normalize("NFKC", value).strip()
        return display, "text:" + display
    raise ValueError("A mapped dimension contains an unsupported SQL value type.")


def _select_projection_map(sql):
    from app.security import validate_read_only_query

    safe_sql = validate_read_only_query(sql)
    tree = sqlglot.parse_one(safe_sql, read="tsql")
    if not isinstance(tree, exp.Select):
        raise ValueError("Each source query must be one SELECT statement.")
    projections = {}
    for projection in tree.expressions:
        alias = str(projection.alias or "").strip()
        if not alias:
            continue
        key = alias.casefold()
        if key in projections:
            raise ValueError("The source SQL contains duplicate output aliases.")
        expression = projection.this if isinstance(projection, exp.Alias) else projection
        projections[key] = expression
    return tree, projections


def describe_aggregate_output_candidates(result):
    """Describe query output aliases that may be used in a confirmed SUM report."""
    result = result if isinstance(result, dict) else {}
    sql = result.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        return {
            "status": "unavailable",
            "sum_aliases": [],
            "dimension_aliases": [],
            "unsupported_aggregate_aliases": [],
        }
    try:
        tree, projections = _select_projection_map(sql)
    except (ValueError, sqlglot.errors.ParseError):
        return {
            "status": "unavailable",
            "sum_aliases": [],
            "dimension_aliases": [],
            "unsupported_aggregate_aliases": [],
        }

    sum_aliases = []
    dimension_aliases = []
    unsupported = []
    for projection in tree.expressions:
        alias = str(projection.alias or "").strip()
        if not alias:
            continue
        expression = projection.this if isinstance(projection, exp.Alias) else projection
        if isinstance(expression, exp.Sum):
            sum_aliases.append(alias)
        elif any(isinstance(node, exp.AggFunc) for node in expression.walk()):
            unsupported.append(alias)
        elif tree.args.get("group") is not None:
            dimension_aliases.append(alias)

    return {
        "status": "available",
        "sum_aliases": sorted(sum_aliases),
        "dimension_aliases": sorted(dimension_aliases),
        "unsupported_aggregate_aliases": sorted(unsupported),
        "grouped": tree.args.get("group") is not None,
        "method": "read_only_sql_ast_projection_inspection_v1",
        "model_claims_are_evidence": False,
    }


def _validate_source_aggregate(item, mapping, dimension_labels):
    result = item.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("sql"), str):
        raise ValueError("A source did not return an executable SELECT query.")
    data = result.get("data")
    if not isinstance(data, dict):
        raise ValueError("A source did not return structured query data.")
    if data.get("truncated") is not False:
        raise ValueError("A source result is truncated or its completeness is unknown.")

    provenance = result.get("provenance")
    if not isinstance(provenance, dict):
        raise ValueError("A source result has no auditable SQL provenance.")
    if provenance.get("sql") != result["sql"]:
        raise ValueError("The provenance SQL does not match the executed source query.")
    execution = provenance.get("execution")
    if not isinstance(execution, dict) or execution.get("truncated") is not False:
        raise ValueError("SQL provenance does not confirm a complete result.")
    if execution.get("row_count") != data.get("row_count"):
        raise ValueError("SQL provenance row count does not match the source result.")
    if execution.get("returned_columns") != data.get("columns"):
        raise ValueError("SQL provenance columns do not match the source result.")
    source_identity = item.get("source") or {}
    provenance_identity = provenance.get("source") or {}
    for field in ("host", "database"):
        expected = str(source_identity.get(field) or "").strip()
        actual = str(provenance_identity.get(field) or "").strip()
        matches = (
            expected.casefold() == actual.casefold()
            if field == "host" else expected == actual
        )
        if not matches:
            raise ValueError("SQL provenance database identity does not match this source.")
    try:
        expected_port = int(source_identity.get("port") or 1433)
        actual_port = int(provenance_identity.get("port") or 1433)
    except (TypeError, ValueError) as exc:
        raise ValueError("SQL provenance database port is invalid.") from exc
    if expected_port != actual_port:
        raise ValueError("SQL provenance database identity does not match this source.")
    snapshot_id = item.get("snapshot_id")
    if snapshot_id is None or provenance.get("snapshot_id") != snapshot_id:
        raise ValueError("SQL provenance snapshot does not match this source execution.")

    rows = data.get("rows")
    columns = data.get("columns")
    if not isinstance(rows, list) or not isinstance(columns, list):
        raise ValueError("A source result has no row/column structure.")
    if data.get("row_count") != len(rows):
        raise ValueError("A source result row count is inconsistent.")
    if len(rows) > 10000:
        raise ValueError("A source returned too many aggregate rows for reconciliation.")

    measure_column = str(mapping.get("measure_column") or "").strip()
    dimension_columns = mapping.get("dimension_columns")
    if not measure_column or not isinstance(dimension_columns, dict):
        raise ValueError("A source result mapping is incomplete.")
    if set(dimension_columns) != set(dimension_labels):
        raise ValueError("Every source must map the same semantic dimensions.")

    available_column_names = [str(column) for column in columns]
    available_columns = {column.casefold() for column in available_column_names}
    if len(available_columns) != len(available_column_names):
        raise ValueError("The source result contains duplicate output column names.")
    required_columns = [measure_column, *[
        str(dimension_columns[label]) for label in dimension_labels
    ]]
    if any(column.casefold() not in available_columns for column in required_columns):
        raise ValueError("A mapped result column does not exist in this source result.")

    tree, projections = _select_projection_map(result["sql"])
    measure_expression = projections.get(measure_column.casefold())
    if not isinstance(measure_expression, exp.Sum):
        raise ValueError(
            "The mapped measure must be a direct SQL SUM(...) projection with an alias."
        )
    if dimension_labels and tree.args.get("group") is None:
        raise ValueError("A dimensioned source result must be grouped in SQL.")

    for label in dimension_labels:
        column_name = str(dimension_columns[label])
        dimension_expression = projections.get(column_name.casefold())
        if dimension_expression is None:
            raise ValueError("A mapped dimension is not a projected SQL alias.")
        if any(isinstance(node, exp.AggFunc) for node in dimension_expression.walk()):
            raise ValueError("A mapped dimension cannot be an aggregate expression.")

    grouped_rows = {}
    display_dimensions = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("A source returned a malformed aggregate row.")
        row_by_name = {str(name).casefold(): value for name, value in row.items()}
        measure = _decimal_value(row_by_name.get(measure_column.casefold()))
        key_parts = []
        display = {}
        for label in dimension_labels:
            column_name = str(dimension_columns[label]).casefold()
            value, key = _dimension_value(row_by_name.get(column_name))
            key_parts.append(key)
            display[label] = value
        key = tuple(key_parts)
        if key in grouped_rows:
            raise ValueError("A source returned duplicate dimension groups.")
        grouped_rows[key] = measure
        display_dimensions[key] = display

    return grouped_rows, display_dimensions, {
        "row_count": len(rows),
        "measure_column": measure_column,
        "dimension_columns": {
            label: str(dimension_columns[label]) for label in dimension_labels
        },
    }


def aggregate_confirmed_source_results(results, source_ids, contract):
    """Aggregate only SQL SUM outputs after all source and semantic checks pass.

    The caller must pass the complete per-source execution results. No model
    descriptor is used as approval; every source mapping and the non-overlap
    declaration are explicit user attestations tied to this single report run.
    """
    blocked = {
        "status": "blocked",
        "aggregation_allowed": False,
        "execution_status": "not_performed",
        "reason": "",
        "rows": [],
        "model_claims_are_evidence": False,
    }
    source_ids = [str(value) for value in (source_ids or [])]
    if len(source_ids) < 2 or len(set(source_ids)) != len(source_ids):
        return {**blocked, "reason": "At least two unique source IDs are required."}

    result_items = list(results or [])
    result_by_id = {
        str(item.get("source_id")): item
        for item in result_items if isinstance(item, dict)
    }
    if (
        len(result_by_id) != len(result_items)
        or set(result_by_id) != set(source_ids)
    ):
        return {**blocked, "reason": "The result set does not match the requested sources."}
    if any(result_by_id[source_id].get("status") != "success" for source_id in source_ids):
        return {**blocked, "reason": "Every selected source must complete successfully."}

    identities = []
    for source_id in source_ids:
        source = result_by_id[source_id].get("source") or {}
        identity = (
            str(source.get("host") or "").strip().casefold(),
            int(source.get("port") or 1433),
            str(source.get("database") or "").strip().casefold(),
        )
        if not identity[0] or not identity[2]:
            return {**blocked, "reason": "A source identity is missing."}
        identities.append(identity)
    if len(set(identities)) != len(identities):
        return {**blocked, "reason": "The same database is registered more than once."}

    if not isinstance(contract, dict):
        return {**blocked, "reason": "An explicit aggregation contract is required."}
    if contract.get("disjoint_sources_confirmed") is not True:
        return {**blocked, "reason": "Source data partitions have not been confirmed as disjoint."}
    disjointness_note = str(contract.get("disjointness_note") or "").strip()
    if len(disjointness_note) < 10:
        return {**blocked, "reason": "A meaningful source non-overlap confirmation note is required."}

    measure_label = str(contract.get("measure_label") or "").strip()
    mappings = contract.get("source_mappings")
    if not measure_label or not isinstance(mappings, list):
        return {**blocked, "reason": "The measure label and per-source mappings are required."}
    mapping_by_id = {
        str(item.get("source_id")): item
        for item in mappings if isinstance(item, dict)
    }
    if len(mapping_by_id) != len(mappings) or set(mapping_by_id) != set(source_ids):
        return {**blocked, "reason": "Exactly one explicit mapping is required for every source."}

    first_mapping = mapping_by_id[source_ids[0]]
    first_dimensions = first_mapping.get("dimension_columns")
    if not isinstance(first_dimensions, dict) or len(first_dimensions) > 8:
        return {**blocked, "reason": "At most eight shared dimension mappings are allowed."}
    dimension_labels = sorted(str(label) for label in first_dimensions)
    reserved_labels = {"source_count", "source_contributions"}
    normalised_dimension_labels = {label.casefold() for label in dimension_labels}
    if (
        any(not label or label != label.strip() for label in dimension_labels)
        or len(normalised_dimension_labels) != len(dimension_labels)
        or normalised_dimension_labels & reserved_labels
        or measure_label.casefold() in reserved_labels
        or measure_label.casefold() in normalised_dimension_labels
    ):
        return {**blocked, "reason": "Measure and dimension labels must be unique and non-reserved."}
    if not dimension_labels:
        dimension_labels = []

    descriptor_values = {}
    for field in DESCRIPTOR_FIELDS:
        values = []
        for source_id in source_ids:
            mapping = mapping_by_id[source_id]
            value = str(mapping.get(field) or "").strip()
            if not value:
                return {**blocked, "reason": f"The {field} descriptor is missing for a source."}
            values.append(_normalise_descriptor(value))
        if len(set(values)) != 1:
            return {
                **blocked,
                "reason": f"Sources have incompatible {field} descriptors.",
                "dimensions": {field: {"status": "mismatch", "values": sorted(set(values))}},
            }
        descriptor_values[field] = values[0]

    for source_id in source_ids:
        mapping = mapping_by_id[source_id]
        note = str(mapping.get("confirmation_note") or "").strip()
        if len(note) < 5:
            return {**blocked, "reason": "Each source mapping needs an explicit confirmation note."}
        dimensions = mapping.get("dimension_columns")
        if not isinstance(dimensions, dict) or set(dimensions) != set(dimension_labels):
            return {**blocked, "reason": "Every source must map identical semantic dimensions."}
        mapped_columns = [str(value or "").strip() for value in dimensions.values()]
        measure_column = str(mapping.get("measure_column") or "").strip()
        raw_dimension_columns = [str(value or "") for value in dimensions.values()]
        if (
            any(not value or value != value.strip() for value in raw_dimension_columns)
            or len({value.casefold() for value in mapped_columns}) != len(mapped_columns)
            or measure_column.casefold() in {value.casefold() for value in mapped_columns}
        ):
            return {**blocked, "reason": "Mapped SQL output columns must be distinct and non-empty."}

    aggregated = {}
    source_summaries = []
    for source_id in source_ids:
        try:
            values_by_group, dimensions_by_group, mapping_summary = _validate_source_aggregate(
                result_by_id[source_id], mapping_by_id[source_id], dimension_labels
            )
        except (ValueError, sqlglot.errors.ParseError) as exc:
            return {
                **blocked,
                "reason": f"{result_by_id[source_id].get('display_name') or source_id}: {exc}",
                "failed_source_id": source_id,
            }
        source_total = Decimal("0")
        for key, value in values_by_group.items():
            source_total += value
            entry = aggregated.setdefault(key, {
                "dimensions": dimensions_by_group[key],
                "total": Decimal("0"),
                "source_contributions": {},
            })
            entry["total"] += value
            entry["source_contributions"][source_id] = value
        source_summaries.append({
            "source_id": source_id,
            "display_name": result_by_id[source_id].get("display_name", source_id),
            **mapping_summary,
            "total": str(source_total),
            "row_count": len(values_by_group),
            "snapshot_id": result_by_id[source_id].get("snapshot_id"),
            "sql": result_by_id[source_id]["result"]["sql"],
            "provenance": result_by_id[source_id]["result"].get("provenance"),
        })

    output_rows = []
    for key in sorted(aggregated, key=lambda value: tuple(str(part) for part in value)):
        entry = aggregated[key]
        row = dict(entry["dimensions"])
        row[measure_label] = str(entry["total"])
        row["source_count"] = len(entry["source_contributions"])
        row["source_contributions"] = [
            {"source_id": source_id, "value": str(entry["source_contributions"][source_id])}
            for source_id in source_ids if source_id in entry["source_contributions"]
        ]
        output_rows.append(row)

    total = sum((item["total"] for item in aggregated.values()), Decimal("0"))
    return {
        "status": "aggregated",
        "aggregation_allowed": True,
        "execution_status": "completed",
        "reason": (
            "All source SQL statements returned complete SUM aggregates. "
            "Semantic descriptors and dimension mappings match, and the user attested "
            "that the selected source data partitions do not overlap."
        ),
        "measure_label": measure_label,
        "descriptors": descriptor_values,
        "dimensions": dimension_labels,
        "total": str(total),
        "row_count": len(output_rows),
        "rows": output_rows,
        "source_summaries": source_summaries,
        "method": "user_confirmed_semantics_plus_sql_sum_and_disjoint_source_attestation_v1",
        "model_claims_are_evidence": False,
        "user_attestations": {
            "disjoint_sources_confirmed": True,
            "disjointness_note": disjointness_note,
            "per_source_mapping_confirmed": True,
        },
    }
