"""Conservative discovery of possible relationships without declared foreign keys."""
import re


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


def discover_unconstrained_relationships(profile, candidate_ids=None, max_pairs=500):
    """Return probable column links, never promoted to verified FK relationships.

    A pair is emitted only for an exact normalized column-name match and
    compatible SQL types. The evidence is intentionally conservative.
    """
    tables = profile.get("tables", [])
    selected = set(candidate_ids) if candidate_ids is not None else {
        str(table.get("table_id")) for table in tables
    }
    by_id = {str(table.get("table_id")): table for table in tables}
    buckets = {}
    for table_id in sorted(selected):
        table = by_id.get(table_id)
        if not table:
            continue
        for column in table.get("columns", []):
            name = _norm(column.get("column"))
            if not name or name in {"id", "rowguid", "timestamp"}:
                continue
            buckets.setdefault(name, []).append((table, column))

    results = []
    for normalized_name, entries in sorted(buckets.items()):
        entries.sort(key=lambda pair: str(pair[0].get("table_id")))
        for index, (left_table, left_column) in enumerate(entries):
            for right_table, right_column in entries[index + 1:]:
                left_id = str(left_table.get("table_id"))
                right_id = str(right_table.get("table_id"))
                if left_id == right_id:
                    continue
                if not _compatible(left_column.get("data_type"), right_column.get("data_type")):
                    continue
                results.append({
                    "from_table_id": left_id,
                    "to_table_id": right_id,
                    "from_table": {
                        "schema": left_table.get("schema"),
                        "table": left_table.get("table"),
                        "column": left_column.get("column"),
                        "data_type": left_column.get("data_type"),
                    },
                    "to_table": {
                        "schema": right_table.get("schema"),
                        "table": right_table.get("table"),
                        "column": right_column.get("column"),
                        "data_type": right_column.get("data_type"),
                    },
                    "normalized_column_name": normalized_name,
                    "evidence_type": "probable_column_name_and_type_match",
                    "confidence": "low",
                    "verified": False,
                    "limitations": [
                        "No declared foreign key proves this relationship.",
                        "Matching names and compatible types do not prove equal values or business meaning.",
                        "A read-only data validation query is required before using this link in a factual answer.",
                    ],
                })
                if len(results) >= max_pairs:
                    return {"relationships": results, "truncated": True,
                            "candidate_pair_count": len(results)}
    return {"relationships": results, "truncated": False,
            "candidate_pair_count": len(results)}
