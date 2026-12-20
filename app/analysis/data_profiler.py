import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from math import sqrt
import time


SAMPLE_ROWS_PER_TABLE = 8
MAX_TABLES_PER_ANALYSIS = 12000
MAX_RELATIONSHIP_COLUMNS = 10000
MAX_PROFILE_SECONDS = 180
EXCLUDED_TYPES = {
    "image", "binary", "varbinary", "timestamp", "rowversion",
    "geography", "geometry", "hierarchyid", "xml",
}

DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time"}
NUMERIC_TYPES = {"tinyint", "smallint", "int", "bigint", "decimal", "numeric",
                 "money", "smallmoney", "float", "real"}
TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
DEFAULT_SENSITIVE_NAME_PATTERNS = (
    r"password|passwd|pwd|secret|token|credential|api.?key",
    r"national.?id|ssn|tax.?id|passport|birth.?date|date.?of.?birth|dob",
    r"bank.?account|account.?number|iban|swift|routing.?number|card.?number|"
    r"credit.?card|debit.?card|cvv|cvc|(?:^|[_\W])pin(?:$|[_\W])|card.?pin",
    r"phone|telephone|mobile|cell.?phone|email|e.?mail|address|postal.?code|"
    r"zip.?code|first.?name|last.?name|full.?name|person.?name",
    r"کد.?ملی|شناسه.?ملی|رمز|گذرواژه|کلید.?محرمانه|توکن|"
    r"تلفن|موبایل|همراه|ایمیل|پست.?الکترونیک|آدرس|نشانی|"
    r"شماره.?حساب|شماره.?کارت|شماره.?شبا|شماره.?ملی|"
    r"تاریخ.?تولد|نام.?و.?نام.?خانوادگی|نام.?خانوادگی",
)
SENSITIVE_NAME = re.compile("|".join(DEFAULT_SENSITIVE_NAME_PATTERNS), re.IGNORECASE)


def _quote(identifier):
    return "[" + str(identifier).replace("]", "]]") + "]"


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



def _sample_statistics(values, sampled_rows, data_type):
    non_null = [value for value in values if value is not None]
    distinct_count = len({str(value) for value in non_null})
    result = {
        "sample_non_null_count": len(non_null),
        "sample_null_count": sampled_rows - len(non_null),
        "sample_distinct_count": distinct_count,
        "sample_null_ratio": ((sampled_rows - len(non_null)) / sampled_rows
                              if sampled_rows else None),
        "sample_distinct_ratio": (distinct_count / len(non_null)
                                  if non_null else None),
    }
    kind = str(data_type or "").casefold()
    if kind in NUMERIC_TYPES and non_null:
        numbers = []
        for value in non_null:
            try:
                number = value if isinstance(value, Decimal) else Decimal(str(value))
                if number.is_finite():
                    numbers.append(number)
            except (TypeError, ValueError, ArithmeticError):
                continue
        if numbers:
            mean = sum(numbers, Decimal(0)) / Decimal(len(numbers))
            # Preserve exact decimal precision for financial min/max/mean.
            # Standard deviation is a descriptive sample statistic and is
            # emitted as float to keep the result JSON-friendly.
            variance = sum(
                (float(number - mean) ** 2 for number in numbers), 0.0
            ) / len(numbers)
            result.update({
                "sample_min": min(numbers), "sample_max": max(numbers),
                "sample_mean": mean,
                "sample_stddev": sqrt(variance),
            })
    elif kind in DATE_TYPES and non_null:
        try:
            result.update({"sample_min": min(non_null).isoformat(),
                           "sample_max": max(non_null).isoformat()})
        except (TypeError, ValueError, AttributeError):
            pass
    elif kind in TEXT_TYPES and non_null:
        lengths = [len(str(value)) for value in non_null]
        result.update({"sample_min_length": min(lengths),
                       "sample_max_length": max(lengths),
                       "sample_mean_length": sum(lengths) / len(lengths)})
    return result


class DataProfiler:
    """Read-only profiling; raw samples are transient and never returned or persisted."""

    VERSION = "database_wide_profile_v11"

    def __init__(self, sample_rows=SAMPLE_ROWS_PER_TABLE,
                 max_columns=200, max_tables=MAX_TABLES_PER_ANALYSIS,
                 sensitive_name_patterns=None, excluded_types=None,
                 query_timeout_seconds=5, max_elapsed_seconds=MAX_PROFILE_SECONDS):
        self.sample_rows = max(1, int(sample_rows))
        # None means every eligible column. Kept for backwards-compatible injection.
        self.max_columns = max_columns
        self.max_tables = max(1, int(max_tables))
        self.query_timeout_seconds = max(1, int(query_timeout_seconds))
        self.max_elapsed_seconds = max(1, int(max_elapsed_seconds))
        patterns = (DEFAULT_SENSITIVE_NAME_PATTERNS if sensitive_name_patterns is None
                    else tuple(sensitive_name_patterns))
        self.sensitive_name = re.compile("|".join(patterns), re.IGNORECASE) if patterns else None
        self.excluded_types = (set(EXCLUDED_TYPES) if excluded_types is None
                               else {str(value).casefold() for value in excluded_types})

    def profile(self, connection, snapshot):
        catalog = snapshot.get("catalog", {})
        tables = catalog.get("table_details", [])
        columns = catalog.get("columns", [])
        foreign_keys = catalog.get("foreign_keys", [])
        by_table = {}
        for column in columns:
            key = (str(column.get("schema_name") or "").casefold(),
                   str(column.get("object_name") or "").casefold())
            by_table.setdefault(key, []).append(column)

        links = Counter()
        for fk in foreign_keys:
            parent = (str(fk.get("parent_schema") or "").casefold(),
                      str(fk.get("parent_table") or "").casefold())
            target = (str(fk.get("referenced_schema") or "").casefold(),
                      str(fk.get("referenced_table") or "").casefold())
            links[parent] += 1
            links[target] += 1

        profiles = []
        failures = []
        sample_value_sets = []
        relationship_sampling_truncated = False
        started_at = time.monotonic()
        processed_table_count = 0
        budget_exhausted = False
        if tables:
            connection.timeout = self.query_timeout_seconds
        cursor = connection.cursor() if tables else None
        try:
            for table_index, table in enumerate(tables[:self.max_tables], start=1):
                if time.monotonic() - started_at >= self.max_elapsed_seconds:
                    budget_exhausted = True
                    break
                processed_table_count = table_index
                schema = str(table.get("schema_name") or "")
                name = str(table.get("table_name") or "")
                table_columns = by_table.get((schema.casefold(), name.casefold()), [])
                if not schema or not name:
                    continue

                eligible = [
                    col for col in table_columns
                    if str(col.get("data_type") or "").casefold() not in self.excluded_types
                    and col.get("column_name")
                    and not (self.sensitive_name and self.sensitive_name.search(
                        str(col.get("column_name"))
                    ))
                ]
                total_eligible_columns = len(eligible)
                if self.max_columns is not None:
                    eligible = eligible[:max(1, int(self.max_columns))]

                value_profiles = []
                sampled_rows = 0
                if eligible:
                    projection = ", ".join(_quote(col["column_name"]) for col in eligible)
                    sql = (f"SELECT TOP ({self.sample_rows}) {projection} "
                           f"FROM {_quote(schema)}.{_quote(name)}")
                    try:
                        cursor.execute(sql)
                        rows = cursor.fetchmany(self.sample_rows)
                        sampled_rows = len(rows)
                        for index, col in enumerate(eligible):
                            values = [row[index] for row in rows if index < len(row)]
                            non_null = [value for value in values if value is not None]
                            kinds = Counter(_value_kind(value) for value in non_null)
                            data_type = str(col.get("data_type") or "").casefold()
                            from app.analysis.value_relationships import (
                                canonicalize_sample_value, value_type_family,
                            )
                            family = value_type_family(data_type)
                            raw_values = {}
                            signatures = set()
                            for value in non_null:
                                signature = canonicalize_sample_value(value, family)
                                if signature is not None:
                                    signatures.add(signature)
                                    raw_values.setdefault(signature, value)
                            if family and len(signatures) >= 3:
                                if len(sample_value_sets) < MAX_RELATIONSHIP_COLUMNS:
                                    sample_value_sets.append({
                                    "table_id": f"T{table_index:05d}",
                                    "schema": schema, "table": name,
                                    "column": str(col["column_name"]),
                                    "data_type": data_type, "type_family": family,
                                    "values": signatures,
                                    "raw_values": raw_values,
                                    "distinct_ratio": (
                                        len(signatures) / len(non_null) if non_null else 0
                                    ),
                                    })
                                else:
                                    relationship_sampling_truncated = True
                            from app.analysis.semantic_columns import classify_column
                            from app.analysis.value_semantics import extract_value_semantics
                            value_profiles.append({
                                "column": str(col["column_name"]),
                                "semantic_roles": classify_column(col),
                                "data_type": data_type,
                                "is_nullable": bool(col.get("is_nullable", True)),
                                "is_identity": bool(col.get("is_identity", False)),
                                **_sample_statistics(values, sampled_rows, data_type),
                                "sample_value_kinds": dict(kinds),
                                "sample_value_semantics": (
                                    extract_value_semantics(values)
                                    if data_type in TEXT_TYPES else {}
                                ),
                                "semantic_tokens": sorted(set(re.findall(
                                    r"[\w]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(col["column_name"]).replace("_", " ")).casefold()
                                ))),
                            })
                    except Exception as exc:
                        failures.append({
                            "schema": schema, "table": name,
                            "error": type(exc).__name__,
                        })

                relationship_count = links[(schema.casefold(), name.casefold())]
                row_estimate = table.get("approximate_row_count")
                profiles.append({
                    "table_id": f"T{table_index:05d}",
                    "schema": schema,
                    "table": name,
                    "semantic_tokens": sorted(set(re.findall(
                        r"[\w]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", f"{schema} {name}".replace("_", " ")).casefold()
                    ))),
                    "column_count": len(table_columns),
                    "profiled_column_count": len(value_profiles),
                    "sampled_rows": sampled_rows,
                    "approximate_row_count": row_estimate,
                    "relationship_count": relationship_count,
                    "columns": value_profiles,
                    "profiling_error": any(
                        item["schema"] == schema and item["table"] == name
                        for item in failures
                    ),
                    "column_profile_truncated": total_eligible_columns > len(eligible),
                })
        finally:
            if cursor is not None:
                cursor.close()

        identity_map = {
            item["table_id"]: {"schema": item["schema"], "table": item["table"]}
            for item in profiles
        }
        from app.analysis.value_relationships import discover_sample_value_relationships
        from app.analysis.relationship_validator import (
            build_static_sql_join_hypotheses, validate_sample_value_relationships,
        )

        data_relationships = discover_sample_value_relationships(sample_value_sets)
        discovered_links = list(data_relationships.get("relationships", []))
        static_join_links = build_static_sql_join_hypotheses(
            snapshot.get("module_analysis"), identity_map, sample_value_sets,
        )
        # Reserve a deterministic part of the validation budget for SQL JOINs
        # already present in database modules; overlap-only candidates cannot
        # consume the entire budget before these independent structural clues.
        selected_data_links = discovered_links[:10]
        selected_keys = {
            tuple(sorted((
                (str(item.get("from_table_id")), str((item.get("from_table") or {}).get("column") or "").casefold()),
                (str(item.get("to_table_id")), str((item.get("to_table") or {}).get("column") or "").casefold()),
            )))
            for item in selected_data_links
        }
        selected_static_links = []
        for item in static_join_links:
            key = tuple(sorted((
                (str(item.get("from_table_id")), str((item.get("from_table") or {}).get("column") or "").casefold()),
                (str(item.get("to_table_id")), str((item.get("to_table") or {}).get("column") or "").casefold()),
            )))
            if key not in selected_keys:
                selected_static_links.append(item)
                selected_keys.add(key)
            if len(selected_static_links) >= 10:
                break
        data_relationships["relationships"] = (
            selected_data_links + selected_static_links + discovered_links[10:]
        )
        data_relationships = validate_sample_value_relationships(
            connection, sample_value_sets, data_relationships, snapshot,
            timeout=self.query_timeout_seconds, max_relationships=20,
        )
        data_relationships["static_sql_join_candidate_count"] = len(static_join_links)
        data_relationships["static_sql_join_validation_candidate_count"] = len(
            selected_static_links
        )
        data_relationships["truncated"] = (
            bool(data_relationships.get("truncated")) or relationship_sampling_truncated
        )
        data_relationships["sampled_column_limit"] = MAX_RELATIONSHIP_COLUMNS
        table_truncated = len(tables) > processed_table_count
        column_truncated_table_count = sum(
            bool(item.get("column_profile_truncated")) for item in profiles
        )
        truncated = (
            table_truncated or column_truncated_table_count > 0
            or relationship_sampling_truncated
        )
        return {
            "method": self.VERSION,
            "profiled_table_count": sum(not item["profiling_error"] for item in profiles),
            "total_table_count": len(tables),
            "indexed_table_count": len(profiles),
            "truncated": truncated,
            "table_truncated": table_truncated,
            "column_truncated_table_count": column_truncated_table_count,
            "relationship_sampling_truncated": relationship_sampling_truncated,
            "budget_exhausted": budget_exhausted,
            "processed_table_count": processed_table_count,
            "failed_table_count": len(failures),
            "failures": failures[:200],
            # Preserve every table. Question-specific retrieval happens later.
            "tables": profiles,
            "table_identity_map": identity_map,
            "data_relationships": data_relationships,
            "raw_values_disclosed": False,
            "sampling_policy": {
                "sample_rows_per_table": self.sample_rows,
                "sample_method": "bounded_top_n_without_order",
                "sample_is_statistically_representative": False,
                "max_tables": self.max_tables,
                "max_columns_per_table": self.max_columns,
                "max_elapsed_seconds": self.max_elapsed_seconds,
                "query_timeout_seconds": self.query_timeout_seconds,
                "max_relationship_columns": MAX_RELATIONSHIP_COLUMNS,
                "sensitive_name_filter_enabled": self.sensitive_name is not None,
                "value_relationship_discovery": "sample_overlap_without_raw_value_retention",
                "excluded_sql_types": sorted(self.excluded_types),
            },
        }
