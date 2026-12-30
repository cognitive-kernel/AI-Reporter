"""Conservative, sample-based data-quality signals.

This module never labels records invalid from a small sample. It reports measurable
signals with their sample size and explicitly preserves the distinction between
a quality warning and a proven business-rule violation.
"""
from __future__ import annotations


_MIN_SIGNAL_SAMPLE = 8


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def analyze_profile_quality(profile):
    profile = profile if isinstance(profile, dict) else {}
    tables = [item for item in profile.get("tables", []) if isinstance(item, dict)]
    table_results = []
    totals = {
        "tables_analyzed": 0,
        "columns_analyzed": 0,
        "signals": 0,
        "high_severity_signals": 0,
        "medium_severity_signals": 0,
        "low_severity_signals": 0,
        "columns_with_missing_values": 0,
        "columns_with_empty_values": 0,
        "constant_columns": 0,
        "mixed_format_columns": 0,
        "text_encoded_numeric_or_date_columns": 0,
        "candidate_key_columns": 0,
        "assessed_columns": 0,
        "insufficient_sample_columns": 0,
        "columns_without_sample": 0,
        "columns_without_detected_signals": 0,
    }

    for table in tables:
        columns = [item for item in table.get("columns", []) if isinstance(item, dict)]
        column_results = []
        for column in columns:
            deep_rows = int(_number(table.get("deep_sampled_rows")) or 0)
            shallow_rows = int(_number(table.get("sampled_rows")) or 0)
            sample_rows = deep_rows or shallow_rows
            row_estimate = _number(table.get("approximate_row_count"))
            sample_covers_estimated_table = bool(
                sample_rows > 0 and row_estimate is not None
                and row_estimate > 0 and sample_rows >= row_estimate
            )
            assessment_eligible = (
                assessment_eligible or sample_covers_estimated_table
            )
            if sample_rows <= 0:
                totals["columns_analyzed"] += 1
                totals["columns_without_sample"] += 1
                column_results.append({
                    "column": str(column.get("column") or ""),
                    "data_type": str(column.get("data_type") or "").casefold(),
                    "sample_size": 0,
                    "sample_source": "none",
                    "assessment_status": "no_sample",
                    "minimum_required_sample_size": _MIN_SIGNAL_SAMPLE,
                    "sample_covers_estimated_table": False,
                    "null_ratio": None,
                    "distinct_ratio": None,
                    "signals": [],
                })
                continue
            deep = deep_rows > 0
            assessed = assessment_eligible
            totals["assessed_columns" if assessed else "insufficient_sample_columns"] += 1
            prefix = "deep_" if deep else ""
            nonnull = _number(column.get(prefix + "sample_non_null_count"))
            null_ratio = _number(column.get(prefix + "sample_null_ratio"))
            distinct_count = _number(column.get(prefix + "sample_distinct_count"))
            distinct_ratio = _number(column.get(prefix + "sample_distinct_ratio"))
            kinds = column.get(prefix + "sample_value_kinds")
            if not isinstance(kinds, dict):
                kinds = column.get("sample_value_kinds") or {}
            kinds = {
                str(key): int(value)
                for key, value in kinds.items()
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
            }
            if nonnull is None:
                nonnull = max(0, sample_rows - round((null_ratio or 0) * sample_rows))
            if null_ratio is None:
                null_ratio = max(0.0, min(1.0, (sample_rows - nonnull) / sample_rows))
            empty_count = kinds.get("empty", 0)
            empty_ratio = empty_count / sample_rows
            data_type = str(column.get("data_type") or "").casefold()
            signals = []

            if sample_rows >= _MIN_SIGNAL_SAMPLE and null_ratio >= 0.5:
                signals.append({
                    "code": "high_null_ratio", "severity": "high",
                    "observed_ratio": round(null_ratio, 4),
                    "message": "بیش از نیمی از نمونه این ستون NULL است.",
                })
            elif sample_rows >= _MIN_SIGNAL_SAMPLE and null_ratio >= 0.1:
                signals.append({
                    "code": "null_values_present", "severity": "medium",
                    "observed_ratio": round(null_ratio, 4),
                    "message": "در نمونه این ستون مقدار NULL مشاهده شده است.",
                })
            if sample_rows >= _MIN_SIGNAL_SAMPLE and empty_ratio >= 0.1:
                signals.append({
                    "code": "empty_text_values", "severity": "medium",
                    "observed_ratio": round(empty_ratio, 4),
                    "message": "مقادیر متنی خالی در نمونه مشاهده شده‌اند.",
                })
            if (sample_rows >= _MIN_SIGNAL_SAMPLE and nonnull >= _MIN_SIGNAL_SAMPLE
                    and distinct_count is not None and distinct_count <= 1):
                signals.append({
                    "code": "constant_column", "severity": "low",
                    "observed_distinct_count": int(distinct_count),
                    "message": "تمام مقادیر غیرNULL نمونه یکسان هستند.",
                })
            text_kinds = {
                key for key in ("text", "numeric_like", "date_like", "email_like", "phone_like")
                if kinds.get(key, 0) > 0
            }
            if sample_rows >= _MIN_SIGNAL_SAMPLE and len(text_kinds) > 1:
                signals.append({
                    "code": "mixed_text_formats", "severity": "medium",
                    "observed_kinds": sorted(text_kinds),
                    "message": "چند الگوی متفاوت مقدار متنی در یک ستون دیده شده است.",
                })
            if (sample_rows >= _MIN_SIGNAL_SAMPLE and data_type in {
                    "char", "nchar", "varchar", "nvarchar", "text", "ntext"
                } and nonnull > 0):
                numeric_date_count = sum(
                    kinds.get(key, 0) for key in ("numeric_like", "date_like")
                )
                if numeric_date_count / nonnull >= 0.8:
                    signals.append({
                        "code": "text_encoded_numeric_or_date", "severity": "low",
                        "observed_ratio": round(numeric_date_count / nonnull, 4),
                        "message": "بخش عمده نمونه متنی، شکل عدد یا تاریخ دارد؛ نوع ذخیره‌سازی نیازمند بررسی است.",
                    })
            if (sample_rows >= 20 and nonnull >= 20 and null_ratio <= 0.01
                    and distinct_ratio is not None and distinct_ratio >= 0.98):
                signals.append({
                    "code": "candidate_key", "severity": "low",
                    "observed_distinct_ratio": round(distinct_ratio, 4),
                    "message": "این ستون در نمونه ویژگی یک شناسه یکتا را دارد؛ یکتایی کل جدول هنوز اثبات نشده است.",
                })

            if assessed and not signals:
                totals["columns_without_detected_signals"] += 1

            for signal in signals:
                totals["signals"] += 1
                totals[signal["severity"] + "_severity_signals"] += 1
                if signal["code"] in {"high_null_ratio", "null_values_present"}:
                    totals["columns_with_missing_values"] += 1
                elif signal["code"] == "empty_text_values":
                    totals["columns_with_empty_values"] += 1
                elif signal["code"] == "constant_column":
                    totals["constant_columns"] += 1
                elif signal["code"] == "mixed_text_formats":
                    totals["mixed_format_columns"] += 1
                elif signal["code"] == "text_encoded_numeric_or_date":
                    totals["text_encoded_numeric_or_date_columns"] += 1
                elif signal["code"] == "candidate_key":
                    totals["candidate_key_columns"] += 1

            totals["columns_analyzed"] += 1
            column_results.append({
                "column": str(column.get("column") or ""),
                "data_type": data_type,
                "sample_size": sample_rows,
                "sample_source": "deep" if deep else "shallow",
                "assessment_status": (
                    "assessed_with_signals" if assessed and signals
                    else "assessed_no_signal_detected" if assessed
                    else "insufficient_sample"
                ),
                "minimum_required_sample_size": _MIN_SIGNAL_SAMPLE,
                "sample_covers_estimated_table": sample_covers_estimated_table,
                "assessment_scope": (
                    "sample_matches_catalog_row_estimate"
                    if sample_covers_estimated_table else "minimum_sample_threshold"
                ),
                "null_ratio": round(null_ratio, 4),
                "distinct_ratio": (
                    round(distinct_ratio, 4) if distinct_ratio is not None else None
                ),
                "signals": signals,
            })

        if columns:
            totals["tables_analyzed"] += 1
        if column_results:
            table_results.append({
                "table_id": str(table.get("table_id") or ""),
                "schema": str(table.get("schema") or ""),
                "table": str(table.get("table") or ""),
                "sample_size": int(_number(table.get("deep_sampled_rows"))
                                   or _number(table.get("sampled_rows")) or 0),
                "columns": column_results,
            })

    return {
        "method": "conservative_sample_quality_signals_v2_assessment_coverage",
        "status": (
            "no_sample" if totals["columns_without_sample"] == totals["columns_analyzed"]
            else "partially_assessed" if (
                totals["insufficient_sample_columns"] or totals["columns_without_sample"]
            )
            else "assessed"
        ),
        "minimum_required_sample_size": _MIN_SIGNAL_SAMPLE,
        "summary": totals,
        "tables": table_results,
        "interpretation": (
            "Signals are sample-based investigation leads, not proof of invalid data. "
            "Sampling uses bounded TOP queries without guaranteed statistical representativeness. "
            "Business-rule validity requires explicit rules or broader live SQL validation."
        ),
        "raw_values_disclosed": False,
    }
