import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal


MAX_COLUMNS_PER_TABLE = 24
SAMPLE_ROWS_PER_TABLE = 8
MAX_TABLES_PER_ANALYSIS = 12000

DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
NUMERIC_TYPES = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                 "money", "smallmoney", "float", "real"}
TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
SENSITIVE_NAME = re.compile(
    r"password|passwd|secret|token|credential|national.?id|ssn|"
    r"کد.?ملی|رمز|گذرواژه|تلفن|موبایل|email|آدرس|address",
    re.IGNORECASE,
)


def _quote(identifier):
    return "[" + str(identifier).replace("]", "]]") + "]"


def _safe_key(row):
    return (str(row.get("schema_name") or "").casefold(),
            str(row.get("table_name") or row.get("name") or "").casefold())


def _value_kind(value):
    if value is None:
        return "null"
    if isinstance(value, (datetime, date)):
        return "date"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "numeric"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "binary"
    text = str(value).strip()
    if not text:
        return "empty"
    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", text):
        return "date_like"
    if re.fullmatch(r"[+-]?[\d,]+(?:\.\d+)?", text):
        return "numeric_like"
    if re.fullmatch(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text):
        return "email_like"
    if re.fullmatch(r"\+?[\d ()-]{7,}", text):
        return "phone_like"
    return "text"


class DataProfiler:
    """Read-only, value-shape profiling. Raw cell values never leave this class."""

    def __init__(self, sample_rows=SAMPLE_ROWS_PER_TABLE,
                 max_columns=MAX_COLUMNS_PER_TABLE,
                 max_tables=MAX_TABLES_PER_ANALYSIS):
        self.sample_rows = sample_rows
        self.max_columns = max_columns
        self.max_tables = max_tables

    def profile(self, connection, snapshot):
        catalog = snapshot.get("catalog", {})
        tables = catalog.get("table_details", [])
        columns = catalog.get("columns", [])
        foreign_keys = catalog.get("foreign_keys", [])
        by_table = {}
        for column in columns:
            by_table.setdefault((str(column.get("schema_name") or "").casefold(),
                                 str(column.get("object_name") or "").casefold()), []).append(column)

        links = Counter()
        for fk in foreign_keys:
            parent = (str(fk.get("parent_schema") or "").casefold(),
                      str(fk.get("parent_table") or "").casefold())
            target = (str(fk.get("referenced_schema") or "").casefold(),
                      str(fk.get("referenced_table") or "").casefold())
            links[parent] += 1
            links[target] += 1

        ranked = []
        profiled = 0
        failures = []
        connection.timeout = 5
        cursor = connection.cursor()
        try:
            for table_index, table in enumerate(tables[:self.max_tables], start=1):
                schema = str(table.get("schema_name") or "")
                name = str(table.get("table_name") or "")
                table_columns = by_table.get((schema.casefold(), name.casefold()), [])
                if not schema or not name or not table_columns:
                    continue
                eligible = [col for col in table_columns
                            if str(col.get("data_type") or "").casefold()
                            not in {"image", "binary", "varbinary", "timestamp", "rowversion", "geography", "geometry", "hierarchyid", "xml"}]
                eligible = eligible[:self.max_columns]
                if not eligible:
                    continue
                selected = []
                for col in eligible:
                    col_name = str(col.get("column_name") or "")
                    if not col_name or SENSITIVE_NAME.search(col_name):
                        continue
                    selected.append(col)
                if not selected:
                    continue
                projection = ", ".join(_quote(col["column_name"]) for col in selected)
                sql = (f"SELECT TOP ({int(self.sample_rows)}) {projection} "
                       f"FROM {_quote(schema)}.{_quote(name)}")
                try:
                    cursor.execute(sql)
                    rows = cursor.fetchmany(self.sample_rows)
                except Exception as exc:
                    failures.append({"schema": schema, "table": name,
                                     "error": type(exc).__name__})
                    continue
                profiled += 1
                score = 0
                signals = []
                value_profiles = []
                row_count = len(rows)
                for index, col in enumerate(selected):
                    col_name = str(col.get("column_name") or "")
                    data_type = str(col.get("data_type") or "").casefold()
                    values = [row[index] for row in rows if index < len(row)]
                    non_null = [value for value in values if value is not None]
                    kinds = Counter(_value_kind(value) for value in non_null)
                    distinct = len({str(value) for value in non_null})
                    cardinality = distinct / max(1, len(non_null))
                    col_score = 0
                    if data_type in DATE_TYPES or "date" in kinds or "date_like" in kinds:
                        col_score += 3
                        signals.append("date_field")
                    if data_type in NUMERIC_TYPES or "numeric" in kinds or "numeric_like" in kinds:
                        col_score += 2
                        signals.append("numeric_measure")
                    if data_type in TEXT_TYPES and non_null and cardinality < 0.8:
                        col_score += 1
                        signals.append("categorical_text")
                    if len(non_null) >= 3 and cardinality >= 0.8:
                        col_score += 1
                        signals.append("high_cardinality_field")
                    if col.get("is_identity") or "uniqueidentifier" in data_type:
                        col_score += 1
                        signals.append("identifier_field")
                    score += col_score
                    value_profiles.append({
                        "column": col_name,
                        "data_type": data_type,
                        "null_count": row_count - len(non_null),
                        "distinct_sample_count": distinct,
                        "sample_value_kinds": dict(kinds),
                    })
                relationship_count = links[(schema.casefold(), name.casefold())]
                score += min(relationship_count, 5) * 2
                if relationship_count:
                    signals.append("foreign_key_connected")
                row_estimate = table.get("approximate_row_count")
                if isinstance(row_estimate, int) and row_estimate > 0:
                    score += 1
                    signals.append("populated_table")
                ranked.append({
                    "table_id": f"T{table_index:05d}", "schema": schema, "table": name, "_schema": schema, "_table": name, "score": score,
                    "sampled_rows": row_count, "approximate_row_count": row_estimate,
                    "relationship_count": relationship_count,
                    "signals": sorted(set(signals)),
                    "column_profiles": value_profiles,
                })
        finally:
            cursor.close()

        ranked.sort(key=lambda item: (item["score"], item["relationship_count"],
                                      item["approximate_row_count"] or 0), reverse=True)
        identity_map = {item["table_id"]: {"schema": item.pop("_schema"), "table": item.pop("_table")} for item in ranked}
        return {
            "method": "read_only_sample_value_shape_and_catalog_relationship_analysis",
            "profiled_table_count": profiled,
            "total_table_count": len(tables),
            "truncated": len(tables) > self.max_tables,
            "failed_table_count": len(failures),
            "failures": failures[:50],
            "candidates": ranked[:30],
            "table_identity_map": identity_map,
            "raw_values_disclosed": False,
        }
