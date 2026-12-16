"""Conservative discovery of possible relationships without declared foreign keys."""
import re
from collections import defaultdict


_NUMERIC_TYPES = {
    "tinyint", "smallint", "int", "bigint", "decimal", "numeric",
    "money", "smallmoney",
}
_TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
_DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"}


def _norm(value):
    value = str(value or "").replace("ي", "ی").replace("ك", "ک")
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    return re.sub(r"[^\w]+", "_", value).strip("_").casefold()


def _compatible(left, right):
    a, b = str(left or "").casefold(), str(right or "").casefold()
    if a == b:
        return True
    if a in _NUMERIC_TYPES and b in _NUMERIC_TYPES:
        return True
    if a in _TEXT_TYPES and b in _TEXT_TYPES:
        return True
    return a in _DATE_TYPES and b in _DATE_TYPES


def _metadata_columns(snapshot):
    """Return single-column unique keys and usable leading index columns."""
    catalog = (snapshot or {}).get("catalog", {})
    unique = set()
    indexed = set()

    constraints = defaultdict(dict)
    for area in ("primary_keys", "unique_constraints"):
        for item in catalog.get(area, []):
            identity = (
                str(item.get("schema_name") or "").casefold(),
                str(item.get("table_name") or "").casefold(),
                str(item.get("constraint_name") or "").casefold(),
            )
            column = str(item.get("column_name") or "").casefold()
            if not all(identity) or not column:
                continue
            try:
                ordinal = int(item.get("key_ordinal") or 0)
            except (TypeError, ValueError):
                ordinal = 0
            if ordinal > 0:
                constraints[(area, *identity)][ordinal] = column

    for (_, schema, table, _), key_columns in constraints.items():
        ordered = [key_columns[key] for key in sorted(key_columns)]
        if not ordered:
            continue
        indexed.add((schema, table, ordered[0]))
        if len(ordered) == 1:
            unique.add((schema, table, ordered[0]))

    indexes = defaultdict(lambda: {
        "unique": False, "usable": True, "key_columns": {},
    })
    for item in catalog.get("indexes", []):
        schema = str(item.get("schema_name") or "").casefold()
        table = str(item.get("table_name") or "").casefold()
        index_name = str(item.get("index_name") or "").casefold()
        column = str(item.get("column_name") or "").casefold()
        if not schema or not table or not index_name:
            continue
        entry = indexes[(schema, table, index_name)]
        entry["unique"] = entry["unique"] or bool(item.get("is_unique"))
        entry["usable"] = entry["usable"] and not bool(
            item.get("is_disabled") or item.get("is_hypothetical")
            or item.get("has_filter")
        )
        if column and not bool(item.get("is_included_column")):
            try:
                ordinal = int(item.get("key_ordinal") or 0)
            except (TypeError, ValueError):
                ordinal = 0
            if ordinal > 0:
                entry["key_columns"][ordinal] = column

    for (schema, table, _), entry in indexes.items():
        if not entry["usable"] or not entry["key_columns"]:
            continue
        ordered = [entry["key_columns"][key] for key in sorted(entry["key_columns"])]
        indexed.add((schema, table, ordered[0]))
        if entry["unique"] and len(ordered) == 1:
            unique.add((schema, table, ordered[0]))

    return unique, indexed

def discover_unconstrained_relationships(
    profile, candidate_ids=None, max_pairs=500, snapshot=None
):
    """Return low-confidence name/type and key-metadata relationship candidates.

    Metadata-only candidates require a catalog unique key on one endpoint, an
    index on the other endpoint, compatible SQL types and adequate sample
    cardinality. They remain hypotheses and are never promoted to verified FKs.
    """
    tables = profile.get("tables", [])
    selected = {str(value) for value in candidate_ids} if candidate_ids is not None else {
        str(table.get("table_id")) for table in tables
    }
    by_id = {str(table.get("table_id")): table for table in tables}
    entries = []
    name_buckets = defaultdict(list)
    unique_columns, indexed_columns = _metadata_columns(snapshot)

    for table_id in sorted(selected):
        table = by_id.get(table_id)
        if not table:
            continue
        for column in table.get("columns", []):
            name = _norm(column.get("column"))
            if name and name not in {"id", "rowguid", "timestamp"}:
                name_buckets[name].append((table, column))
            entries.append((table, column))

    results = []
    seen = set()

    def add_pair(left_table, left_column, right_table, right_column,
                 evidence_type, evidence):
        left_id = str(left_table.get("table_id"))
        right_id = str(right_table.get("table_id"))
        if left_id == right_id or not _compatible(
            left_column.get("data_type"), right_column.get("data_type")
        ):
            return
        left_name = str(left_column.get("column") or "")
        right_name = str(right_column.get("column") or "")
        pair_key = (left_id, left_name.casefold(), right_id, right_name.casefold())
        reverse_key = (right_id, right_name.casefold(), left_id, left_name.casefold())
        canonical = min(pair_key, reverse_key)
        if canonical in seen:
            return
        seen.add(canonical)
        results.append({
            "from_table_id": left_id,
            "to_table_id": right_id,
            "from_table": {
                "schema": left_table.get("schema"),
                "table": left_table.get("table"),
                "column": left_name,
                "data_type": left_column.get("data_type"),
            },
            "to_table": {
                "schema": right_table.get("schema"),
                "table": right_table.get("table"),
                "column": right_name,
                "data_type": right_column.get("data_type"),
            },
            "evidence_type": evidence_type,
            "metadata_evidence": evidence,
            "confidence": "low",
            "verified": False,
            "limitations": [
                "No declared foreign key proves this relationship.",
                "Compatible metadata and indexes do not prove equal values or business meaning.",
                "A bounded read-only data validation query is required before factual use.",
            ],
        })

    # Name-independent metadata candidates are deliberately stricter.
    for index, (left_table, left_column) in enumerate(entries):
        left_key = (
            str(left_table.get("schema") or "").casefold(),
            str(left_table.get("table") or "").casefold(),
            str(left_column.get("column") or "").casefold(),
        )
        left_unique = left_key in unique_columns
        left_indexed = left_key in indexed_columns
        for right_table, right_column in entries[index + 1:]:
            right_key = (
                str(right_table.get("schema") or "").casefold(),
                str(right_table.get("table") or "").casefold(),
                str(right_column.get("column") or "").casefold(),
            )
            if str(left_table.get("table_id")) == str(right_table.get("table_id")):
                continue
            right_unique = right_key in unique_columns
            right_indexed = right_key in indexed_columns
            if not ((left_unique and right_indexed) or (right_unique and left_indexed)):
                continue
            if not _compatible(
                left_column.get("data_type"), right_column.get("data_type")
            ):
                continue
            left_distinct = int(left_column.get("sample_distinct_count") or 0)
            right_distinct = int(right_column.get("sample_distinct_count") or 0)
            left_ratio = float(left_column.get("sample_distinct_ratio") or 0)
            right_ratio = float(right_column.get("sample_distinct_ratio") or 0)
            if min(left_distinct, right_distinct) < 3 or min(left_ratio, right_ratio) < 0.6:
                continue
            add_pair(
                left_table, left_column, right_table, right_column,
                "probable_metadata_match",
                {
                    "left_unique_key": left_unique,
                    "right_unique_key": right_unique,
                    "left_indexed": left_indexed,
                    "right_indexed": right_indexed,
                    "left_sample_distinct_count": left_distinct,
                    "right_sample_distinct_count": right_distinct,
                    "left_sample_distinct_ratio": left_ratio,
                    "right_sample_distinct_ratio": right_ratio,
                },
            )
            if len(results) >= max_pairs:
                return {"relationships": results, "truncated": True,
                        "candidate_pair_count": len(results)}


    # Existing lexical evidence remains a separate, low-confidence signal.
    for normalized_name, bucket in sorted(name_buckets.items()):
        bucket.sort(key=lambda pair: str(pair[0].get("table_id")))
        for index, (left_table, left_column) in enumerate(bucket):
            for right_table, right_column in bucket[index + 1:]:
                add_pair(
                    left_table, left_column, right_table, right_column,
                    "probable_column_name_and_type_match",
                    {"normalized_column_name": normalized_name},
                )
                if len(results) >= max_pairs:
                    return {"relationships": results, "truncated": True,
                            "candidate_pair_count": len(results)}
    return {"relationships": results, "truncated": False,
            "candidate_pair_count": len(results)}
