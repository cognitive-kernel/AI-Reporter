from decimal import Decimal

import pytest

from app.analysis.report_calculations import (
    ReportCalculationError,
    apply_report_calculations,
)


def test_percent_of_total_adds_deterministic_derived_column():
    result = {
        "columns": ["category", "amount"],
        "rows": [
            {"category": "A", "amount": Decimal("25")},
            {"category": "B", "amount": Decimal("75")},
        ],
        "row_count": 2,
        "truncated": False,
    }

    calculated = apply_report_calculations(result, {
        "version": 1,
        "steps": [{
            "output": "share_percent",
            "label": "سهم درصدی",
            "operation": "percent_of_total",
            "column": "amount",
            "precision": 1,
        }],
    })

    assert calculated["columns"][-1] == "share_percent"
    assert [row["share_percent"] for row in calculated["rows"]] == [
        Decimal("25.0"), Decimal("75.0")
    ]
    assert calculated["calculation_metadata"]["raw_values_disclosed"] is False


def test_rank_supports_dense_and_competition_ties():
    result = {
        "columns": ["score"],
        "rows": [{"score": 10}, {"score": 10}, {"score": 5}],
        "truncated": False,
    }

    apply_report_calculations(result, {
        "version": 1,
        "steps": [{
            "output": "position",
            "operation": "rank",
            "column": "score",
            "direction": "desc",
            "method": "dense",
        }],
    })

    assert [row["position"] for row in result["rows"]] == [1, 1, 2]


def test_round_uses_decimal_half_up():
    result = {
        "columns": ["amount"],
        "rows": [{"amount": Decimal("1.235")}],
        "truncated": False,
    }

    apply_report_calculations(result, {
        "version": 1,
        "steps": [{
            "output": "rounded",
            "operation": "round",
            "column": "amount",
            "precision": 2,
        }],
    })

    assert result["rows"][0]["rounded"] == Decimal("1.24")


def test_percent_of_total_rejects_truncated_result():
    with pytest.raises(
        ReportCalculationError,
        match="percent_of_total_requires_complete_query_result",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [{"amount": 10}],
            "truncated": True,
        }, {
            "version": 1,
            "steps": [{
                "output": "share",
                "operation": "percent_of_total",
                "column": "amount",
            }],
        })


def test_calculation_plan_cannot_reference_unreturned_column():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_column_not_in_query_result",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [{"amount": 10}],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "share",
                "operation": "percent_of_total",
                "column": "missing_column",
            }],
        })


def test_calculation_plan_rejects_executable_or_unknown_operations():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_operation_not_allowed",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [{"amount": 10}],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "arbitrary",
                "operation": "python_eval",
                "column": "amount",
            }],
        })



def test_calculations_preserve_null_values():
    result = {
        "columns": ["amount"],
        "rows": [{"amount": Decimal("20")}, {"amount": None}],
        "truncated": False,
    }

    apply_report_calculations(result, {
        "version": 1,
        "steps": [
            {
                "output": "share",
                "operation": "percent_of_total",
                "column": "amount",
            },
            {
                "output": "rank",
                "operation": "rank",
                "column": "amount",
            },
            {
                "output": "rounded",
                "operation": "round",
                "column": "amount",
            },
        ],
    })

    assert result["rows"][0]["share"] == Decimal("100.00")
    assert result["rows"][1]["share"] is None
    assert result["rows"][0]["rank"] == 1
    assert result["rows"][1]["rank"] is None
    assert result["rows"][1]["rounded"] is None



def test_rejected_later_step_does_not_partially_mutate_result():
    result = {
        "columns": ["amount"],
        "rows": [{"amount": Decimal("12.345")}],
        "truncated": False,
    }
    original_rows = [dict(row) for row in result["rows"]]
    original_columns = list(result["columns"])

    with pytest.raises(ReportCalculationError, match="calculation_operation_not_allowed"):
        apply_report_calculations(result, {
            "version": 1,
            "steps": [
                {
                    "output": "rounded",
                    "operation": "round",
                    "column": "amount",
                    "precision": 2,
                },
                {
                    "output": "unsupported",
                    "operation": "execute_code",
                    "column": "amount",
                },
            ],
        })

    assert result["rows"] == original_rows
    assert result["columns"] == original_columns
    assert "calculation_metadata" not in result


def test_round_reports_decimal_precision_overflow_as_domain_error():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_numeric_precision_exceeded",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [{"amount": Decimal("1E+1000")}],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "rounded",
                "operation": "round",
                "column": "amount",
                "precision": 2,
            }],
        })


def test_calculation_rejects_rows_missing_declared_columns():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_result_row_shape_invalid",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [{}],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "rounded",
                "operation": "round",
                "column": "amount",
            }],
        })


def test_percent_of_total_decimal_division_overflow_is_domain_error():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_numeric_precision_exceeded",
    ):
        apply_report_calculations({
            "columns": ["amount"],
            "rows": [
                {"amount": Decimal("1E+999999")},
                {"amount": Decimal("-1E+999999")},
                {"amount": Decimal("1E-999999")},
            ],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "share",
                "operation": "percent_of_total",
                "column": "amount",
            }],
        })


def test_calculation_rejects_case_insensitive_duplicate_result_columns():
    with pytest.raises(
        ReportCalculationError,
        match="calculation_result_columns_ambiguous",
    ):
        apply_report_calculations({
            "columns": ["Amount", "amount"],
            "rows": [{"Amount": 10, "amount": 20}],
            "truncated": False,
        }, {
            "version": 1,
            "steps": [{
                "output": "rounded",
                "operation": "round",
                "column": "amount",
            }],
        })
