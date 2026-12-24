"""Bounded deterministic calculations over SQL result rows; never executes model code."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re


class ReportCalculationError(ValueError):
    """Raised when a post-query calculation is invalid or unsupported."""


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ALLOWED_OPERATIONS = {"percent_of_total", "rank", "round"}
_MAX_STEPS = 16
_MAX_ROWS = 500


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _column_name(raw, available):
    if not isinstance(raw, str) or not raw.strip():
        raise ReportCalculationError("calculation_column_required")
    matches = [name for name in available if name.casefold() == raw.strip().casefold()]
    if len(matches) != 1:
        raise ReportCalculationError("calculation_column_not_in_query_result")
    return matches[0]


def apply_report_calculations(result, plan):
    """Apply a versioned allow-listed plan to a bounded result set."""
    if plan is None:
        return result
    if not isinstance(plan, dict) or plan.get("version") != 1:
        raise ReportCalculationError("calculation_plan_version_invalid")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_STEPS:
        raise ReportCalculationError("calculation_step_count_invalid")

    rows = result.get("rows") or []
    columns = list(result.get("columns") or [])
    if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
        raise ReportCalculationError("calculation_row_limit_exceeded")
    if any(not isinstance(row, dict) for row in rows):
        raise ReportCalculationError("calculation_result_rows_invalid")

    normalized_steps = []
    warnings = []
    for step in steps:
        if not isinstance(step, dict):
            raise ReportCalculationError("calculation_step_invalid")
        output = step.get("output")
        if not isinstance(output, str) or not _IDENTIFIER.fullmatch(output):
            raise ReportCalculationError("calculation_output_identifier_invalid")
        if any(output.casefold() == item.casefold() for item in columns):
            raise ReportCalculationError("calculation_output_overwrites_existing_column")
        operation = str(step.get("operation") or "").casefold()
        if operation not in _ALLOWED_OPERATIONS:
            raise ReportCalculationError("calculation_operation_not_allowed")
        column = _column_name(step.get("column"), columns)
        label = str(step.get("label") or output)[:100]
        try:
            precision = int(step.get("precision", 2))
        except (TypeError, ValueError):
            raise ReportCalculationError("calculation_precision_invalid") from None
        if not 0 <= precision <= 8:
            raise ReportCalculationError("calculation_precision_out_of_range")

        if operation == "percent_of_total":
            if result.get("truncated"):
                raise ReportCalculationError("percent_of_total_requires_complete_query_result")
            values = [_decimal(row.get(column)) for row in rows]
            if any(value is None for value in values):
                raise ReportCalculationError("percent_of_total_requires_numeric_column")
            total = sum(values, Decimal(0))
            if total == 0:
                calculated = [None for _ in values]
                warnings.append(f"{output}: denominator_is_zero")
            else:
                quantum = Decimal(1).scaleb(-precision)
                calculated = [
                    ((value / total) * Decimal(100)).quantize(
                        quantum, rounding=ROUND_HALF_UP
                    )
                    for value in values
                ]
            for row, value in zip(rows, calculated):
                row[output] = value

        elif operation == "rank":
            values = [_decimal(row.get(column)) for row in rows]
            if any(value is None for value in values):
                raise ReportCalculationError("rank_requires_numeric_column")
            direction = str(step.get("direction") or "desc").casefold()
            method = str(step.get("method") or "competition").casefold()
            if direction not in {"asc", "desc"} or method not in {"competition", "dense"}:
                raise ReportCalculationError("rank_options_invalid")
            ordered = sorted(set(values), reverse=(direction == "desc"))
            ranks = {}
            for index, value in enumerate(ordered, start=1):
                ranks[value] = (
                    index if method == "dense"
                    else 1 + sum(1 for candidate in values if (
                        candidate > value if direction == "desc" else candidate < value
                    ))
                )
            for row, value in zip(rows, values):
                row[output] = ranks[value]

        elif operation == "round":
            values = [_decimal(row.get(column)) for row in rows]
            if any(value is None for value in values):
                raise ReportCalculationError("round_requires_numeric_column")
            quantum = Decimal(1).scaleb(-precision)
            for row, value in zip(rows, values):
                row[output] = value.quantize(quantum, rounding=ROUND_HALF_UP)

        columns.append(output)
        normalized_steps.append({
            "output": output,
            "label": label,
            "operation": operation,
            "source_column": column,
            "precision": precision,
            "direction": step.get("direction") if operation == "rank" else None,
            "method": step.get("method") if operation == "rank" else None,
        })

    result["columns"] = columns
    result["rows"] = rows
    result["calculation_metadata"] = {
        "version": 1,
        "method": "bounded_allowlisted_post_query_calculations_v1",
        "steps": normalized_steps,
        "warnings": warnings,
        "row_count": len(rows),
        "truncated": bool(result.get("truncated")),
        "raw_values_disclosed": False,
    }
    return result
