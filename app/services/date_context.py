"""Persian/Jalali date normalization and explicit calendar range evidence."""
import re
from datetime import date


_PERSIAN_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
)
_PERSIAN_MONTHS = {
    "فروردین": 1,
    "اردیبهشت": 2,
    "خرداد": 3,
    "تیر": 4,
    "مرداد": 5,
    "شهریور": 6,
    "مهر": 7,
    "آبان": 8,
    "آذر": 9,
    "دی": 10,
    "بهمن": 11,
    "اسفند": 12,
}


def _jalali_to_gregorian(year, month, day):
    if not 1 <= month <= 12 or not 1 <= day <= (31 if month <= 6 else 30):
        return None
    if month == 12 and day > 29:
        return None
    adjusted_year = year + 1595
    days = (
        -355668 + 365 * adjusted_year + (adjusted_year // 33) * 8
        + ((adjusted_year % 33 + 3) // 4) + day
    )
    days += (month - 1) * 31 if month < 7 else (month - 7) * 30 + 186
    gregorian_year = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gregorian_year += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gregorian_year += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gregorian_year += (days - 1) // 365
        days = (days - 1) % 365
    gregorian_day = days + 1
    leap = gregorian_year % 4 == 0 and (
        gregorian_year % 100 != 0 or gregorian_year % 400 == 0
    )
    month_lengths = [31, 29 if leap else 28, 31, 30, 31, 30,
                     31, 31, 30, 31, 30, 31]
    gregorian_month = 1
    while gregorian_month <= 12 and gregorian_day > month_lengths[gregorian_month - 1]:
        gregorian_day -= month_lengths[gregorian_month - 1]
        gregorian_month += 1
    return date(gregorian_year, gregorian_month, gregorian_day).isoformat()


def resolve_persian_dates(question):
    """Expose explicit Jalali dates as exact ISO Gregorian evidence for SQL planning."""
    normalized = str(question or "").translate(_PERSIAN_DIGITS)
    matches = re.findall(
        r"(?<!\d)(1[34]\d{2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{1,2})(?!\d)",
        normalized,
    )
    resolved = []
    for year, month, day in matches:
        gregorian = _jalali_to_gregorian(int(year), int(month), int(day))
        if gregorian:
            item = {"jalali": f"{int(year):04d}/{int(month):02d}/{int(day):02d}",
                    "gregorian": gregorian}
            if item not in resolved:
                resolved.append(item)
    return resolved


def resolve_persian_month_ranges(question):
    """Resolve named Jalali months to half-open Gregorian SQL date ranges."""
    normalized = str(question or "").translate(_PERSIAN_DIGITS)
    normalized = (
        normalized.replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
        .replace("ـ", "")
    )
    month_names = "|".join(
        re.escape(name) for name in sorted(_PERSIAN_MONTHS, key=len, reverse=True)
    )
    month_expression = rf"(?:{month_names})"
    patterns = (
        re.compile(
            rf"(?<!\d)(1[34]\d{{2}})\s*(?:سال\s*)?{month_expression}(?:\s*ماه)?(?![\w])"
        ),
        re.compile(
            rf"(?<![\w])(?:ماه\s*)?({month_expression})(?:\s*ماه)?\s*(?:سال\s*)?(1[34]\d{{2}})(?!\d)"
        ),
    )
    resolved = []
    for pattern_index, pattern in enumerate(patterns):
        for match in pattern.finditer(normalized):
            if pattern_index == 0:
                year = int(match.group(1))
                month_name = next(
                    name for name in _PERSIAN_MONTHS
                    if re.search(re.escape(name), match.group(0))
                )
            else:
                month_name = next(
                    name for name in _PERSIAN_MONTHS
                    if re.search(re.escape(name), match.group(1))
                )
                year = int(match.group(2))
            month = _PERSIAN_MONTHS[month_name]
            next_year, next_month = (
                (year + 1, 1) if month == 12 else (year, month + 1)
            )
            start = _jalali_to_gregorian(year, month, 1)
            end = _jalali_to_gregorian(next_year, next_month, 1)
            if not start or not end:
                continue
            item = {
                "jalali_month": f"{year:04d}/{month:02d}",
                "month_name": month_name,
                "gregorian_start": start,
                "gregorian_end_exclusive": end,
                "boundary_semantics": "start_inclusive_end_exclusive",
            }
            if item not in resolved:
                resolved.append(item)
    return resolved

