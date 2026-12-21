"""Name-independent, privacy-conscious value-derived lexical evidence.

Only repeated, low-cardinality, single-token categorical values are exposed as
search terms. High-cardinality values and values resembling direct identifiers
are excluded. No business vocabulary or concept-to-column mapping is used.
"""
import re
from collections import Counter


_TOKEN = re.compile(r"[^\\W\\d_]{3,}", re.UNICODE)
_EMAIL = re.compile(r"[\\w.+-]+@[\\w.-]+\\.[A-Za-z]{2,}", re.UNICODE)
_PHONE = re.compile(r"(?<!\\w)\\+?[\\d ()-]{7,}(?!\\w)")
_UUID = re.compile(r"(?i)\\b[0-9a-f]{8}-[0-9a-f-]{27,}\\b")
_URL = re.compile(r"(?i)\\b(?:https?://|www\\.)\\S+")
_LONG_DIGITS = re.compile(r"\\d{6,}")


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
    if _EMAIL.fullmatch(text):
        return "email_like"
    if _PHONE.fullmatch(text):
        return "phone_like"
    if _UUID.fullmatch(text):
        return "uuid_like"
    if _URL.fullmatch(text):
        return "url_like"
    return "text"


def _observed_category_tokens(non_null, max_terms=20):
    """Extract repeated lexical clues, not row samples or predefined concepts."""
    if len(non_null) < 6:
        return {}, []
    normalized_values = []
    for value in non_null:
        text = str(value).strip()
        if not text or len(text) > 80:
            continue
        if _EMAIL.search(text) or _PHONE.search(text) or _UUID.search(text):
            continue
        if _URL.search(text) or _LONG_DIGITS.search(text):
            continue
        # Multi-token strings may contain names or free-form personal text.
        tokens = _TOKEN.findall(text.casefold())
        if len(tokens) != 1:
            continue
        normalized_values.append(tokens[0])
    distinct_ratio = len(set(normalized_values)) / len(non_null) if non_null else 1
    if not normalized_values or distinct_ratio > 0.5:
        return {}, []
    counts = Counter(normalized_values)
    minimum_frequency = max(3, (len(non_null) + 19) // 20)
    eligible = [
        (token, count) for token, count in counts.items()
        if count >= minimum_frequency
    ]
    eligible.sort(key=lambda item: (-item[1], item[0]))
    frequencies = dict(eligible[:max(1, int(max_terms))])
    return frequencies, list(frequencies)


def extract_value_semantics(values, max_terms=20):
    """Return coarse value shapes and repeated data-derived categorical tokens."""
    sample = list(values or [])
    patterns = Counter(_value_pattern(value) for value in sample)
    non_null = [value for value in sample if value is not None]
    lengths = [len(str(value).strip()) for value in non_null]
    distinct_count = len({str(value) for value in non_null})
    token_frequencies, observed_tokens = _observed_category_tokens(
        non_null, max_terms=max_terms
    )
    return {
        "concepts": [],
        "matched_terms": {},
        "observed_tokens": observed_tokens,
        "observed_token_frequencies": token_frequencies,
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
        "lexical_evidence_method": "repeated_low_cardinality_single_token_values_v1",
    }
