import hashlib
import json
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
DEEP_PROFILE_MAX_TABLES = MAX_TABLES_PER_ANALYSIS
DEEP_PROFILE_MAX_COLUMNS = 80
DEEP_PROFILE_SAMPLE_ROWS = 128
DEEP_PROFILE_MAX_SECONDS = 45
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


def _sample_signature(value, family):
    from app.analysis.value_relationships import canonicalize_sample_value
    canonical = canonicalize_sample_value(value, family)
    if canonical is None:
        return None
    return hashlib.sha256(
        (str(family) + "\\0" + str(canonical)).encode("utf-8")
    ).hexdigest()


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


def _deep_profile_score(table):
    """Rank tables by generic sampled data shape; never inspect object names."""
    columns = table.get("columns", [])
    date_count = sum(
        str(item.get("data_type") or "").casefold() in DATE_TYPES
        or bool({"date", "date_like"} & set((item.get("sample_value_kinds") or {}).keys()))
        for item in columns
    )
    numeric_count = sum(
        str(item.get("data_type") or "").casefold() in NUMERIC_TYPES
        or bool({"numeric", "numeric_like"} & set((item.get("sample_value_kinds") or {}).keys()))
        for item in columns
    )
    text_count = sum(str(item.get("data_type") or "").casefold() in TEXT_TYPES
                     for item in columns)
    high_cardinality = sum(
        (item.get("sample_distinct_ratio") or 0) >= 0.8
        and (item.get("sample_distinct_count") or 0) >= 3
        for item in columns
    )
    low_cardinality_text = sum(
        str(item.get("data_type") or "").casefold() in TEXT_TYPES
        and 2 <= int(item.get("sample_distinct_count") or 0) <= 8
        and (item.get("sample_non_null_count") or 0) >= 6
        and (item.get("sample_distinct_ratio") or 1) <= 0.5
        for item in columns
    )
    populated = sum(int(item.get("sample_non_null_count") or 0) > 0
                    for item in columns)
    score = (
        min(date_count, 8) * 3 + min(numeric_count, 16) * 3
        + min(text_count, 16) + min(high_cardinality, 8) * 2
        + min(low_cardinality_text, 8) * 3
        + min(populated, 24) + min(int(table.get("relationship_count") or 0), 12) * 4
    )
    if table.get("profiling_error") or not table.get("sampled_rows"):
        return 0
    return score if date_count or numeric_count or high_cardinality or low_cardinality_text else 0



_DEEP_PROFILE_TABLE_FIELDS = (
    "deep_profile_status", "deep_sampled_rows",
    "deep_profiled_column_count", "deep_profile_columns_truncated",
    "deep_profile_error",
)


def deep_profile_table_key(schema, table):
    """Return an unambiguous key for arbitrary SQL Server schema/table identifiers."""
    return json.dumps(
        [str(schema or "").strip().casefold(), str(table or "").strip().casefold()],
        ensure_ascii=False, separators=(",", ":"),
    )


def _deep_profile_table_key(table):
    return deep_profile_table_key(table.get("schema"), table.get("table"))


def _deep_profile_fingerprint(table, max_columns, sample_rows, context=None):
    columns = []
    for item in table.get("columns", []):
        if not isinstance(item, dict):
            continue
        columns.append({
            key: item.get(key) for key in (
                "column", "data_type", "sample_non_null_count", "sample_null_count",
                "sample_distinct_count", "sample_min", "sample_max", "sample_mean",
                "sample_value_kinds", "shallow_sample_value_semantics",
            ) if key in item
        })
    payload = {
        "context": context or {},
        "schema": table.get("schema"),
        "table": table.get("table"),
        "max_columns": int(max_columns),
        "sample_rows": int(sample_rows),
        "columns": columns,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _deep_profile_checkpoint_payload(table):
    return {
        "table_fields": {
            key: table[key] for key in _DEEP_PROFILE_TABLE_FIELDS if key in table
        },
        "columns": [
            {
                "column": item.get("column"),
                **{
                    key: value for key, value in item.items()
                    if key.startswith("deep_")
                },
            }
            for item in table.get("columns", [])
            if isinstance(item, dict)
        ],
    }


def _restore_deep_profile_checkpoint(table, payload):
    if not isinstance(payload, dict):
        return False
    table_fields = payload.get("table_fields")
    columns = payload.get("columns")
    if not isinstance(table_fields, dict) or not isinstance(columns, list):
        return False
    by_name = {
        str(item.get("column")): item for item in table.get("columns", [])
        if isinstance(item, dict) and item.get("column")
    }
    for key in _DEEP_PROFILE_TABLE_FIELDS:
        if key in table_fields:
            table[key] = table_fields[key]
    for saved in columns:
        if not isinstance(saved, dict) or not saved.get("column"):
            continue
        target = by_name.get(str(saved["column"]))
        if target is None:
            continue
        for key, value in saved.items():
            if key != "column" and key.startswith("deep_"):
                target[key] = value
        deep_semantics = saved.get("deep_sample_value_semantics")
        if deep_semantics:
            target["sample_value_semantics"] = deep_semantics
    return table.get("deep_profile_status") in {"sampled", "no_eligible_columns"}


def _clear_deep_profile_result(table):
    for key in _DEEP_PROFILE_TABLE_FIELDS:
        table.pop(key, None)
    for column in table.get("columns", []):
        if isinstance(column, dict):
            for key in list(column):
                if key.startswith("deep_"):
                    column.pop(key, None)


def _deep_profile_candidate_tables(
    connection, profiles, timeout=5, max_tables=DEEP_PROFILE_MAX_TABLES,
    max_columns=DEEP_PROFILE_MAX_COLUMNS, sample_rows=DEEP_PROFILE_SAMPLE_ROWS,
    max_elapsed_seconds=DEEP_PROFILE_MAX_SECONDS,
    checkpoint_load=None, checkpoint_save=None, queue_callback=None,
    fingerprint_context=None,
):
    """Collect or resume a deeper bounded sample for data-shaped candidate tables."""

    ranked = sorted(
        ((_deep_profile_score(table), table) for table in profiles),
        key=lambda item: (item[0], str(item[1].get("table_id") or "")),
        reverse=True,
    )
    candidates = [table for score, table in ranked if score > 0]
    candidate_fingerprints = {}
    completed_keys = []
    pending = []
    restored_truncated = False
    for table in candidates:
        key = _deep_profile_table_key(table)
        fingerprint = _deep_profile_fingerprint(
            table, max_columns, sample_rows, fingerprint_context
        )
        candidate_fingerprints[key] = fingerprint
        cached = checkpoint_load(key, fingerprint) if checkpoint_load else None
        if cached and _restore_deep_profile_checkpoint(table, cached):
            completed_keys.append(key)
            restored_truncated = (
                restored_truncated or bool(table.get("deep_profile_columns_truncated"))
            )
        else:
            _clear_deep_profile_result(table)
            pending.append(table)
    selected = pending[:max(1, int(max_tables))]
    summary = {
        "method": "bounded_second_pass_data_shape_sample_v2_resumable",
        "candidate_table_count": len(candidates),
        "selected_table_count": len(selected),
        "reused_table_count": len(completed_keys),
        "pending_table_count": len(pending),
        "sample_rows_per_table": max(1, int(sample_rows)),
        "max_columns_per_table": max(1, int(max_columns)),
        "max_elapsed_seconds": max(0, int(max_elapsed_seconds)),
        "attempted_table_count": 0,
        "failed_table_count": 0,
        "completed_table_keys": list(completed_keys),
        "pending_table_keys": [_deep_profile_table_key(item) for item in pending],
        "budget_exhausted": False,
        "truncated": len(pending) > len(selected) or restored_truncated,
        "raw_values_disclosed": False,
    }

    completed_key_set = set(completed_keys)
    pending_key_set = {_deep_profile_table_key(item) for item in pending}

    def publish_queue(include_keys=False, last_completed=None):
        summary["completed_table_count"] = len(completed_key_set)
        summary["pending_table_count"] = len(pending_key_set)
        if include_keys:
            summary["completed_table_keys"] = sorted(completed_key_set)
            summary["pending_table_keys"] = [
                _deep_profile_table_key(item) for item in candidates
                if _deep_profile_table_key(item) in pending_key_set
            ]
        if queue_callback:
            payload = {
                "candidate_table_count": len(candidates),
                "completed_table_count": len(completed_key_set),
                "pending_table_count": len(pending_key_set),
            }
            if include_keys:
                payload.update({
                    "candidate_table_keys": [_deep_profile_table_key(item) for item in candidates],
                    "completed_table_keys": summary["completed_table_keys"],
                    "pending_table_keys": summary["pending_table_keys"],
                })
            if last_completed:
                payload["last_completed_table_key"] = last_completed
            queue_callback(payload)

    publish_queue(include_keys=True)
    if not selected:
        summary["truncated"] = bool(summary["pending_table_count"])
        summary["elapsed_seconds"] = 0.0
        return summary

    started = time.monotonic()
    connection.timeout = max(1, int(timeout))
    cursor = None
    try:
        for table in selected:
            remaining = max_elapsed_seconds - (time.monotonic() - started)
            if remaining <= 0:
                summary["budget_exhausted"] = True
                summary["truncated"] = True
                break
            columns = [
                item for item in table.get("columns", [])
                if isinstance(item, dict) and item.get("column")
            ]
            chosen = columns[:max(1, int(max_columns))]
            if not chosen:
                table["deep_profile_status"] = "no_eligible_columns"
                key = _deep_profile_table_key(table)
                if checkpoint_save:
                    checkpoint_save(
                        key, candidate_fingerprints[key],
                        _deep_profile_checkpoint_payload(table),
                    )
                completed_keys.append(key)
                completed_key_set.add(key)
                pending_key_set.discard(key)
                publish_queue(last_completed=key)
                continue
            schema, name = str(table.get("schema") or ""), str(table.get("table") or "")
            if not schema or not name:
                table["deep_profile_status"] = "invalid_catalog_identity"
                continue
            projection = ", ".join(_quote(item["column"]) for item in chosen)
            sql = (
                f"SELECT TOP ({max(1, int(sample_rows))}) {projection} "
                f"FROM {_quote(schema)}.{_quote(name)}"
            )
            try:
                if cursor is None:
                    cursor = connection.cursor()
                connection.timeout = max(1, min(int(timeout), int(remaining)))
                cursor.execute(sql)
                rows = cursor.fetchmany(max(1, int(sample_rows)))
                sampled_rows = len(rows)
                for index, column in enumerate(chosen):
                    values = [row[index] for row in rows if index < len(row)]
                    non_null = [value for value in values if value is not None]
                    data_type = str(column.get("data_type") or "").casefold()
                    from app.analysis.value_semantics import extract_value_semantics
                    kinds = Counter(_value_kind(value) for value in non_null)
                    statistics = _sample_statistics(values, sampled_rows, data_type)
                    column.update({
                        "deep_" + key: value for key, value in statistics.items()
                    })
                    column["deep_sample_value_kinds"] = dict(kinds)
                    deep_semantics = (
                        extract_value_semantics(values) if data_type in TEXT_TYPES else {}
                    )
                    column["deep_sample_value_semantics"] = deep_semantics
                    if deep_semantics:
                        column["sample_value_semantics"] = deep_semantics
                table["deep_profile_status"] = "sampled"
                table["deep_sampled_rows"] = sampled_rows
                table["deep_profiled_column_count"] = len(chosen)
                table["deep_profile_columns_truncated"] = len(columns) > len(chosen)
                if table["deep_profile_columns_truncated"]:
                    summary["truncated"] = True
                summary["attempted_table_count"] += 1
                key = _deep_profile_table_key(table)
                if checkpoint_save:
                    checkpoint_save(
                        key, candidate_fingerprints[key],
                        _deep_profile_checkpoint_payload(table),
                    )
                completed_keys.append(key)
                completed_key_set.add(key)
                pending_key_set.discard(key)
                publish_queue(last_completed=key)
            except Exception as exc:
                table["deep_profile_status"] = "query_failed"
                table["deep_profile_error"] = type(exc).__name__
                summary["failed_table_count"] += 1
                summary["truncated"] = True
    finally:
        if cursor is not None:
            cursor.close()
    publish_queue(include_keys=True)
    if summary["pending_table_count"] or summary["failed_table_count"]:
        summary["truncated"] = True
    summary["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return summary


class DataProfiler:
    """Read-only profiling; raw samples are transient and never returned or persisted."""

    VERSION = "database_wide_profile_v19_resumable_table_checkpoints_hash_only_samples"

    def __init__(self, sample_rows=SAMPLE_ROWS_PER_TABLE,
                 max_columns=200, max_tables=MAX_TABLES_PER_ANALYSIS,
                 sensitive_name_patterns=None, excluded_types=None,
                 query_timeout_seconds=5, max_elapsed_seconds=MAX_PROFILE_SECONDS,
                 deep_profile_max_tables=DEEP_PROFILE_MAX_TABLES,
                 deep_profile_max_columns=DEEP_PROFILE_MAX_COLUMNS,
                 deep_sample_rows=DEEP_PROFILE_SAMPLE_ROWS,
                 deep_profile_max_elapsed_seconds=DEEP_PROFILE_MAX_SECONDS):
        self.sample_rows = max(1, int(sample_rows))
        # None means every eligible column. Kept for backwards-compatible injection.
        self.max_columns = max_columns
        self.max_tables = max(1, int(max_tables))
        self.query_timeout_seconds = max(1, int(query_timeout_seconds))
        self.max_elapsed_seconds = max(1, int(max_elapsed_seconds))
        self.deep_profile_max_tables = max(1, int(deep_profile_max_tables))
        self.deep_profile_max_columns = max(1, int(deep_profile_max_columns))
        self.deep_sample_rows = max(1, int(deep_sample_rows))
        self.deep_profile_max_elapsed_seconds = max(1, int(deep_profile_max_elapsed_seconds))
        patterns = (DEFAULT_SENSITIVE_NAME_PATTERNS if sensitive_name_patterns is None
                    else tuple(sensitive_name_patterns))
        self.sensitive_name = re.compile("|".join(patterns), re.IGNORECASE) if patterns else None
        self.excluded_types = (set(EXCLUDED_TYPES) if excluded_types is None
                               else {str(value).casefold() for value in excluded_types})


    def profile_views(
        self, connection, snapshot, progress_callback=None, checkpoint_load=None,
        checkpoint_save=None, queue_callback=None, fingerprint_context=None,
        table_checkpoint_load=None, table_checkpoint_save=None,
    ):
        """Profile SQL Server views separately from base tables.

        Views are read with bounded SELECT TOP queries and stored in a separate
        profile namespace so Change Tracking table identities remain correct.
        """
        catalog = (snapshot or {}).get("catalog") or {}
        views = catalog.get("view_details") or []
        if not views:
            return {
                "method": self.VERSION,
                "object_type": "VIEW",
                "total_view_count": 0,
                "profiled_view_count": 0,
                "failed_view_count": 0,
                "truncated": False,
                "views": [],
                "raw_values_disclosed": False,
            }
        view_snapshot = {
            "catalog": {
                **catalog,
                "table_details": views,
                "foreign_keys": [],
            }
        }
        result = self.profile(
            connection, view_snapshot,
            progress_callback=progress_callback,
            checkpoint_load=checkpoint_load,
            checkpoint_save=checkpoint_save,
            queue_callback=queue_callback,
            fingerprint_context=fingerprint_context,
            table_checkpoint_load=table_checkpoint_load,
            table_checkpoint_save=table_checkpoint_save,
        )
        view_profiles = []
        for item in result.get("tables", []):
            copied = dict(item)
            raw_id = str(copied.get("table_id") or "")
            copied["table_id"] = "V" + raw_id[1:] if raw_id.startswith("T") else raw_id
            copied["object_type"] = "VIEW"
            view_profiles.append(copied)
        return {
            "method": self.VERSION,
            "object_type": "VIEW",
            "total_view_count": len(views),
            "profiled_view_count": sum(
                not item.get("profiling_error") for item in view_profiles
            ),
            "failed_view_count": sum(
                bool(item.get("profiling_error")) for item in view_profiles
            ),
            "truncated": bool(result.get("truncated")),
            "truncation_reasons": list(result.get("truncation_reasons") or []),
            "views": view_profiles,
            "view_identity_map": {
                item["table_id"]: {"schema": item["schema"], "table": item["table"]}
                for item in view_profiles
            },
            "raw_values_disclosed": False,
            "sampling_policy": result.get("sampling_policy", {}),
        }

    def resume_deep_profiles(
        self, connection, profile, checkpoint_load=None, checkpoint_save=None,
        queue_callback=None, fingerprint_context=None, progress_callback=None,
    ):
        """Resume pending deep-profile candidates without repeating completed tables."""
        tables = profile.get("tables") if isinstance(profile, dict) else None
        if not isinstance(tables, list):
            raise ValueError("A full table profile is required for deep-profile resume")
        summary = _deep_profile_candidate_tables(
            connection, tables,
            timeout=self.query_timeout_seconds,
            max_tables=self.deep_profile_max_tables,
            max_columns=self.deep_profile_max_columns,
            sample_rows=self.deep_sample_rows,
            max_elapsed_seconds=self.deep_profile_max_elapsed_seconds,
            checkpoint_load=checkpoint_load,
            checkpoint_save=checkpoint_save,
            queue_callback=queue_callback,
            fingerprint_context=fingerprint_context or {"profiler_version": self.VERSION},
        )
        profile["deep_profile"] = summary
        reasons = [
            item for item in profile.get("truncation_reasons", [])
            if item != "deep_profile_limit_or_failure"
        ]
        if summary.get("truncated"):
            reasons.append("deep_profile_limit_or_failure")
        profile["truncation_reasons"] = list(dict.fromkeys(reasons))
        profile["truncated"] = bool(reasons)
        if progress_callback:
            progress_callback({
                "stage": "deep_profile_queue",
                "status": "completed" if not summary.get("pending_table_count") else "running",
                "message": (
                    f"پروفایل عمیق: {summary.get('reused_table_count', 0)} جدول بازیابی شد، "
                    f"{summary.get('attempted_table_count', 0)} جدول بررسی شد و "
                    f"{summary.get('pending_table_count', 0)} جدول در صف باقی ماند"
                ),
                "deep_profile": summary,
            })
        return summary

    def profile(
        self, connection, snapshot, progress_callback=None, table_keys=None,
        checkpoint_load=None, checkpoint_save=None, queue_callback=None,
        fingerprint_context=None, table_checkpoint_load=None,
        table_checkpoint_save=None,
    ):
        """Profile the full catalog or exact schema/table identities.

        Table IDs retain their full-catalog ordering so partial profiles can be
        merged without renumbering unchanged tables.
        """
        catalog = snapshot.get("catalog", {})
        all_tables = catalog.get("table_details", [])
        normalized_keys = None
        if table_keys is not None:
            normalized_keys = {
                (str(schema or "").casefold(), str(table or "").casefold())
                for schema, table in table_keys
                if str(schema or "").strip() and str(table or "").strip()
            }
            selected = [
                (index, item) for index, item in enumerate(all_tables, start=1)
                if (
                    str(item.get("schema_name") or "").casefold(),
                    str(item.get("table_name") or "").casefold(),
                ) in normalized_keys
            ]
            selection_truncated = len(selected) > self.max_tables
            selected = selected[:self.max_tables]
        else:
            selected = list(enumerate(all_tables[:self.max_tables], start=1))
            selection_truncated = len(all_tables) > len(selected)
        tables = [item for _, item in selected]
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
        if progress_callback:
            progress_callback({
                "stage": "data_profiling",
                "table_queue": [
                    f"{item.get('schema_name') or ''}.{item.get('table_name') or ''}"
                    for item in tables
                ],
                "total_tables": len(tables),
                "profile_scope": "selected_tables" if normalized_keys is not None else "full_catalog",
            })
        if tables:
            connection.timeout = self.query_timeout_seconds
        cursor = connection.cursor() if tables else None
        try:
            for processed_index, (table_index, table) in enumerate(selected, start=1):
                if time.monotonic() - started_at >= self.max_elapsed_seconds:
                    budget_exhausted = True
                    break
                processed_table_count = table_index
                schema = str(table.get("schema_name") or "")
                name = str(table.get("table_name") or "")
                table_columns = by_table.get((schema.casefold(), name.casefold()), [])
                if not schema or not name:
                    continue

                checkpoint_key = json.dumps(
                    [schema.casefold(), name.casefold()], ensure_ascii=False,
                    separators=(",", ":"),
                )
                checkpoint_fingerprint = hashlib.sha256(json.dumps({
                    "profiler_version": self.VERSION,
                    "schema": schema.casefold(),
                    "table": name.casefold(),
                    "columns": [
                        {
                            "name": item.get("column_name"),
                            "type": item.get("data_type"),
                            "nullable": item.get("is_nullable"),
                            "identity": item.get("is_identity"),
                        }
                        for item in table_columns
                    ],
                    "sample_rows": self.sample_rows,
                    "max_columns": self.max_columns,
                    "sensitive_name_patterns": list(
                        self.sensitive_name.patterns if hasattr(self.sensitive_name, "patterns")
                        else []
                    ),
                    "excluded_types": sorted(self.excluded_types),
                    "object_type": table.get("type_desc") or "USER_TABLE",
                }, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
                cached = (
                    table_checkpoint_load(checkpoint_key, checkpoint_fingerprint)
                    if table_checkpoint_load else None
                )
                if isinstance(cached, dict) and isinstance(cached.get("profile"), dict):
                    cached_profile = dict(cached["profile"])
                    cached_profile["table_id"] = f"T{table_index:05d}"
                    profiles.append(cached_profile)
                    for sample_set in cached.get("sample_value_sets") or []:
                        if isinstance(sample_set, dict):
                            restored_sample = dict(sample_set)
                            restored_sample["table_id"] = f"T{table_index:05d}"
                            restored_sample["values"] = set(
                                restored_sample.get("values") or []
                            )
                            restored_sample["raw_values"] = {}
                            sample_value_sets.append(restored_sample)
                    failures.extend(
                        item for item in (cached.get("failures") or [])
                        if isinstance(item, dict)
                    )
                    if progress_callback:
                        progress_callback({
                            "stage": "data_profiling",
                            "completed_table": f"{schema}.{name}",
                            "processed_tables": processed_index,
                            "total_tables": len(selected),
                            "event_type": "checkpoint_reused",
                        })
                    continue

                if progress_callback:
                    progress_callback({
                        "stage": "data_profiling",
                        "current_table": f"{schema}.{name}",
                        "processed_tables": processed_index,
                        "total_tables": len(selected),
                    })
                table_sample_value_sets = []
                table_failures = []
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
                                signature = _sample_signature(value, family)
                                if signature is not None:
                                    signatures.add(signature)
                                    raw_values.setdefault(signature, value)
                            if family and len(signatures) >= 3:
                                if len(sample_value_sets) < MAX_RELATIONSHIP_COLUMNS:
                                    sample_set = {
                                        "table_id": f"T{table_index:05d}",
                                        "schema": schema, "table": name,
                                        "column": str(col["column_name"]),
                                        "data_type": data_type, "type_family": family,
                                        "values": signatures,
                                        "raw_values": raw_values,
                                        "distinct_ratio": (
                                            len(signatures) / len(non_null) if non_null else 0
                                        ),
                                    }
                                    sample_value_sets.append(sample_set)
                                    table_sample_value_sets.append(sample_set)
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
                                "shallow_sample_value_semantics": (
                                    extract_value_semantics(values)
                                    if data_type in TEXT_TYPES else {}
                                ),
                            })
                    except Exception as exc:
                        failure = {
                            "schema": schema, "table": name,
                            "error": type(exc).__name__,
                        }
                        failures.append(failure)
                        table_failures.append(failure)

                relationship_count = links[(schema.casefold(), name.casefold())]
                row_estimate = table.get("approximate_row_count")
                profile_item = {
                    "table_id": f"T{table_index:05d}",
                    "object_type": "USER_TABLE",
                    "schema": schema,
                    "table": name,
                    "column_count": len(table_columns),
                    "profiled_column_count": len(value_profiles),
                    "sampled_rows": sampled_rows,
                    "approximate_row_count": row_estimate,
                    "relationship_count": relationship_count,
                    "columns": value_profiles,
                    "profiling_error": bool(table_failures),
                    "column_profile_truncated": total_eligible_columns > len(eligible),
                }
                profiles.append(profile_item)
                if table_checkpoint_save and not table_failures:
                    table_checkpoint_save(checkpoint_key, checkpoint_fingerprint, {
                        "profile": profile_item,
                        "sample_value_sets": [
                            {
                                **{key: value for key, value in item.items() if key != "raw_values"},
                                "values": sorted(item.get("values") or []),
                            }
                            for item in table_sample_value_sets
                        ],
                        "failures": [],
                    })
                if progress_callback:
                    progress_callback({
                        "stage": "data_profiling",
                        "completed_table": f"{schema}.{name}",
                        "processed_tables": processed_index,
                        "total_tables": len(selected),
                    })
        finally:
            if cursor is not None:
                cursor.close()

        remaining_profile_budget = (
            0 if budget_exhausted else max(
                0, int(self.max_elapsed_seconds - (time.monotonic() - started_at))
            )
        )
        deep_profile_summary = _deep_profile_candidate_tables(
            connection, profiles,
            timeout=self.query_timeout_seconds,
            max_tables=self.deep_profile_max_tables,
            max_columns=self.deep_profile_max_columns,
            sample_rows=self.deep_sample_rows,
            max_elapsed_seconds=min(
                self.deep_profile_max_elapsed_seconds, remaining_profile_budget
            ),
            checkpoint_load=checkpoint_load,
            checkpoint_save=checkpoint_save,
            queue_callback=queue_callback,
            fingerprint_context=fingerprint_context or {"profiler_version": self.VERSION},
        )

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

        # Checkpoints persist only one-way sample signatures, never sampled cell values.
        # Re-fetch raw values only for the small set of candidate columns being validated.
        sample_lookup = {
            (str(item.get("table_id")), str(item.get("column"))): item
            for item in sample_value_sets
        }
        validation_columns = {}
        for link in data_relationships["relationships"][:20]:
            for table_id_key, table_key, column_key in (
                ("from_table_id", "from_table", "column"),
                ("to_table_id", "to_table", "column"),
            ):
                table_id = str(link.get(table_id_key) or "")
                column = str((link.get(table_key) or {}).get(column_key) or "")
                sampled = sample_lookup.get((table_id, column))
                if sampled and not sampled.get("raw_values"):
                    validation_columns[(table_id, column)] = sampled
        if validation_columns:
            hydration_cursor = connection.cursor()
            try:
                for sampled in validation_columns.values():
                    sql = (
                        f"SELECT TOP ({self.sample_rows}) {_quote(sampled['column'])} "
                        f"FROM {_quote(sampled['schema'])}.{_quote(sampled['table'])}"
                    )
                    try:
                        hydration_cursor.execute(sql)
                        for row in hydration_cursor.fetchmany(self.sample_rows):
                            signature = _sample_signature(row[0], sampled["type_family"])
                            if signature in set(sampled.get("values") or []):
                                sampled.setdefault("raw_values", {}).setdefault(
                                    signature, row[0]
                                )
                    except Exception:
                        continue
            finally:
                hydration_cursor.close()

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
        table_truncated = (
            (len(all_tables) > processed_table_count)
            if normalized_keys is None
            else (selection_truncated or budget_exhausted)
        )
        column_truncated_table_count = sum(
            bool(item.get("column_profile_truncated")) for item in profiles
        )
        truncation_reasons = []
        if table_truncated:
            truncation_reasons.append("table_scan_limit_or_time_budget")
        if column_truncated_table_count:
            truncation_reasons.append("per_table_column_limit")
        if relationship_sampling_truncated:
            truncation_reasons.append("relationship_sample_limit")
        if deep_profile_summary.get("truncated"):
            truncation_reasons.append("deep_profile_limit_or_failure")
        truncated = bool(truncation_reasons)
        return {
            "method": self.VERSION,
            "profiled_table_count": sum(not item["profiling_error"] for item in profiles),
            "total_table_count": len(all_tables),
            "indexed_table_count": len(profiles),
            "truncated": truncated,
            "truncation_reasons": truncation_reasons,
            "deep_profile": deep_profile_summary,
            "table_truncated": table_truncated,
            "column_truncated_table_count": column_truncated_table_count,
            "relationship_sampling_truncated": relationship_sampling_truncated,
            "budget_exhausted": budget_exhausted,
            "processed_table_count": processed_table_count,
            "profile_scope": "selected_tables" if normalized_keys is not None else "full_catalog",
            "selected_table_count": len(selected),
            "failed_table_count": len(failures),
            "failures": failures[:200],
            # Preserve every table. Question-specific retrieval happens later.
            "tables": profiles,
            "table_identity_map": identity_map,
            "data_relationships": data_relationships,
            "raw_values_disclosed": False,
            "sampling_policy": {
                "sample_rows_per_table": self.sample_rows,
                "deep_profile_max_tables": self.deep_profile_max_tables,
                "deep_profile_max_columns": self.deep_profile_max_columns,
                "deep_sample_rows": self.deep_sample_rows,
                "deep_profile_max_elapsed_seconds": self.deep_profile_max_elapsed_seconds,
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
