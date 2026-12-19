from decimal import Decimal

import pytest

from app.analysis.claim_validation import (
    safe_result_summary,
    validate_numeric_claims,
)


@pytest.mark.parametrize(("summary", "result"), [
    ("مجموع برابر 300 است.", {"rows": [{"total": Decimal("300.00")}], "row_count": 1}),
    ("تعداد ۲ ردیف با مبلغ ۱٬۵۰۰", {"rows": [{"amount": 1500}], "row_count": 2}),
    ("No rows were returned: 0", {"rows": [], "row_count": 0}),
])
def test_numeric_claims_match_values_returned_by_sql(summary, result):
    assert validate_numeric_claims(summary, result)["valid"] is True


def test_numeric_claims_reject_model_invented_aggregate_not_returned_by_sql():
    result = {"rows": [{"amount": 100}, {"amount": 200}], "row_count": 2}

    validation = validate_numeric_claims("مجموع فروش 300 است.", result)

    assert validation["valid"] is False
    assert validation["unsupported"] == ["300"]


def test_numeric_claims_reject_non_string_summary():
    assert validate_numeric_claims(None, {"rows": [], "row_count": 0})["valid"] is False


@pytest.mark.parametrize(("result", "expected"), [
    ({"row_count": 0, "truncated": False},
     "پرس‌وجوی SQL اجرا شد، اما هیچ ردیفی برنگشت."),
    ({"row_count": 12, "truncated": False},
     "پرس‌وجوی SQL اجرا شد و 12 ردیف برگرداند."),
    ({"row_count": 12, "truncated": True},
     "پرس‌وجوی SQL اجرا شد و 12 ردیف برگرداند. نتیجه به سقف تعداد ردیف‌های قابل نمایش محدود شده است."),
])
def test_safe_summary_uses_only_grounded_row_count(result, expected):
    assert safe_result_summary(result) == expected
