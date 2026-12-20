"""Name-independent, privacy-preserving value-shape profiling.

No allow-listed business vocabulary is used here. The profiler records only
coarse value-pattern counts and distribution features; it never returns raw
sampled cell values or claims that a pattern means a particular business concept.
"""
import re
from collections import Counter


def _value_pattern(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "numeric"
    text = str(value).strip()
    if not text:
        return "empty"
    if re.fullmatch(r"[+-]?[\\d,]+(?:\\.\\d+)?", text):
        return "numeric_like"
    if re.fullmatch(r"\\d{4}[-/]\\d{1,2}[-/]\\d{1,2}", text):
        return "date_like"
    if re.fullmatch(r"[\\w.+-]+@[\\w.-]+\\.[A-Za-z]{2,}", text):
        return "email_like"
    if re.fullmatch(r"\\+?[\\d ()-]{7,}", text):
        return "phone_like"
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", text):
        return "uuid_like"
    return "text"


def extract_value_semantics(values, max_terms=20):
    """Return generic value-shape evidence without names, labels, or raw values."""
    del max_terms  # Retained for API compatibility; no term allow-list exists.
    sample = list(values or [])
    patterns = Counter(_value_pattern(value) for value in sample)
    non_null = [value for value in sample if value is not None]
    lengths = [len(str(value).strip()) for value in non_null]
    distinct_count = len({str(value) for value in non_null})
    return {
        "concepts": [],
        "matched_terms": {},
        "matched_sample_count": 0,
        "value_shape": {
            "pattern_counts": dict(sorted(patterns.items())),
            "sample_count": len(sample),
            "non_null_count": len(non_null),
            "distinct_count": distinct_count,
            "distinct_ratio": distinct_count / len(non_null) if non_null else None,
            "min_text_length": min(lengths) if lengths else None,
            "max_text_length": max(lengths) if lengths else None,
            "mean_text_length": sum(lengths) / len(lengths) if lengths else None,
        },
        "raw_values_disclosed": False,
    }
