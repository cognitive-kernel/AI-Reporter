"""Discover probable cross-table links from sampled values, independent of names.

Only overlap metrics are returned. Sampled cell values are held transiently by the
DataProfiler pipeline for parameterized validation, then discarded; no raw values
or reusable hashes are returned or persisted.
"""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID


_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney", "float", "real",
}
_TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
_DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
_GUID_TYPES = {"uniqueidentifier"}


def value_type_family(data_type):
    value = str(data_type or "").casefold()
    if value in _NUMERIC_TYPES:
        return "numeric"
    if value in _TEXT_TYPES:
        return "text"
    if value in _DATE_TYPES:
        return "date"
    if value in _GUID_TYPES:
        return "guid"
    return None


def canonicalize_sample_value(value, family):
    """Normalize comparable primitive values without exposing them in results."""
    if value is None or isinstance(value, bool):
        return None
    if family == "numeric":
        try:
            number = value if isinstance(value, Decimal) else Decimal(str(value))
            return str(number.normalize()) if number.is_finite() else None
        except (InvalidOperation, TypeError, ValueError):
            return None
    if family == "date":
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        return str(value).strip() or None
    if family == "guid":
        try:
            return UUID(str(value)).hex
        except (TypeError, ValueError, AttributeError):
            return None
    if family == "text":
        text = str(value).strip().casefold()
        return text if len(text) >= 3 else None
    return None


def discover_sample_value_relationships(sampled_columns, max_relationships=200,
                                        min_shared_values=3, max_value_fanout=40):
    """Find likely joins from actual value overlap, even when identifiers differ.

    This is probabilistic evidence only. A link is never promoted to a declared
    foreign key and must be validated with a bounded read-only SQL query.
    """
    columns = []
    for item in sampled_columns or []:
        values = set(item.get("values") or ())
        if (not item.get("table_id") or not item.get("column")
                or not item.get("type_family") or len(values) < min_shared_values):
            continue
        columns.append({**item, "values": values})

    inverted = defaultdict(list)
    for index, column in enumerate(columns):
        for value in column["values"]:
            inverted[(column["type_family"], value)].append(index)

    shared = Counter()
    shared_fanout = defaultdict(int)
    for indexes in inverted.values():
        if len(indexes) > max_value_fanout:
            continue
        for offset, left_index in enumerate(indexes):
            left = columns[left_index]
            for right_index in indexes[offset + 1:]:
                right = columns[right_index]
                if left["table_id"] == right["table_id"]:
                    continue
                pair = (left_index, right_index)
                shared[pair] += 1
                shared_fanout[pair] = max(shared_fanout[pair], len(indexes))

    results = []
    for (left_index, right_index), overlap in shared.most_common():
        left, right = columns[left_index], columns[right_index]
        if overlap < min_shared_values:
            continue
        left_values, right_values = left["values"], right["values"]
        smaller_coverage = overlap / min(len(left_values), len(right_values))
        larger_coverage = overlap / max(len(left_values), len(right_values))
        if smaller_coverage < 0.6:
            continue
        if max(left.get("distinct_ratio", 0), right.get("distinct_ratio", 0)) < 0.8:
            continue
        results.append({
            "from_table_id": left["table_id"],
            "to_table_id": right["table_id"],
            "from_table": {
                "schema": left.get("schema"), "table": left.get("table"),
                "column": left["column"], "data_type": left.get("data_type"),
                "distinct_count": len(left_values),
                "distinct_ratio": left.get("distinct_ratio"),
            },
            "to_table": {
                "schema": right.get("schema"), "table": right.get("table"),
                "column": right["column"], "data_type": right.get("data_type"),
                "distinct_count": len(right_values),
                "distinct_ratio": right.get("distinct_ratio"),
            },
            "evidence_type": "sampled_value_overlap",
            "shared_distinct_value_count": overlap,
            "max_shared_value_fanout": shared_fanout[(left_index, right_index)],
            "smaller_sample_coverage": round(smaller_coverage, 4),
            "larger_sample_coverage": round(larger_coverage, 4),
            "confidence": "medium" if overlap >= 5 and larger_coverage >= 0.6 else "low",
            "verified": False,
            "limitations": [
                "The link was inferred from bounded samples, not a declared foreign key.",
                "Raw samples are used transiently only for parameterized validation and are not returned or persisted.",
                "A bounded read-only join validation is required before using this link as fact.",
            ],
        })
        from app.analysis.hypothesis_confidence import assess_relationship_hypothesis
        results[-1].update(assess_relationship_hypothesis(results[-1]))
        if len(results) >= max(1, int(max_relationships)):
            break
    return {
        "relationships": results,
        "truncated": len(shared) > len(results),
        "candidate_pair_count": len(shared),
        "method": "sampled_value_overlap_v1",
        "raw_values_disclosed": False,
    }
