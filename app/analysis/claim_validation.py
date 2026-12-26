"""Validate numeric claims in model-generated summaries against SQL results."""
import re
from decimal import Decimal, InvalidOperation
from numbers import Number


_DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
_NUMBER = re.compile(
    r"(?<![\w])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\w])"
)


def _decimal(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, Number) or isinstance(value, Decimal):
        try:
            number = Decimal(str(value))
            return number if number.is_finite() else None
        except (InvalidOperation, ValueError):
            return None
    return None


def _numbers_in_text(value):
    normalized = str(value).translate(_DIGIT_TRANSLATION).replace("٬", ",")
    found = set()
    for match in _NUMBER.finditer(normalized):
        try:
            number = Decimal(match.group(0).replace(",", ""))
            if number.is_finite():
                found.add(number)
        except InvalidOperation:
            continue
    return found


def validate_numeric_claims(summary, query_result):
    """Return whether every numeric literal in a summary exists in SQL result values."""
    if not isinstance(summary, str):
        return {"valid": False, "unsupported": [], "checked_count": 0}

    allowed = set()
    rows = query_result.get("rows", []) if isinstance(query_result, dict) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for value in row.values():
            number = _decimal(value)
            if number is not None:
                allowed.add(number)
            elif isinstance(value, str):
                allowed.update(_numbers_in_text(value))

    if isinstance(query_result, dict):
        for key in ("row_count", "total_count", "returned_count", "count"):
            count_value = _decimal(query_result.get(key))
            if count_value is not None:
                allowed.add(count_value)

    claims = _numbers_in_text(summary)
    unsupported = sorted(claims - allowed)
    return {
        "valid": not unsupported,
        "unsupported": [str(value) for value in unsupported],
        "checked_count": len(claims),
        "method": "exact_numeric_literal_match_against_sql_result",
    }


def safe_result_summary(query_result):
    """Produce a minimal summary containing only the returned-row count."""
    row_count = int(query_result.get("row_count") or 0)
    if row_count == 0:
        message = "پرس‌وجوی SQL اجرا شد، اما هیچ ردیفی برنگشت."
    else:
        message = f"پرس‌وجوی SQL اجرا شد و {row_count:,} ردیف برگرداند."
    if query_result.get("truncated"):
        message += " نتیجه به سقف تعداد ردیف‌های قابل نمایش محدود شده است."
    return message
