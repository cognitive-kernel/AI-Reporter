"""Bounded deterministic calculations over SQL result rows; never executes model code."""
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP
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


def _quantize(value, quantum):
    try:
        return value.quantize(quantum, rounding=ROUND_HALF_UP)
    except DecimalException as exc:
        raise ReportCalculationError("calculation_numeric_precision_exceeded") from exc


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
    if (
        not isinstance(plan, dict)
        or type(plan.get("version")) is not int
        or plan.get("version") != 1
    ):
        raise ReportCalculationError("calculation_plan_version_invalid")
    if set(plan) - {"version", "steps"}:
        raise ReportCalculationError("calculation_plan_fields_invalid")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_STEPS:
        raise ReportCalculationError("calculation_step_count_invalid")

    if not isinstance(result, dict):
        raise ReportCalculationError("calculation_result_invalid")
    source_rows = result.get("rows") or []
    source_columns = result.get("columns") or []
    if not isinstance(source_rows, list) or len(source_rows) > _MAX_ROWS:
        raise ReportCalculationError("calculation_row_limit_exceeded")
    if any(not isinstance(row, dict) for row in source_rows):
        raise ReportCalculationError("calculation_result_rows_invalid")
    if not isinstance(source_columns, list) or any(
        not isinstance(column, str) or not column for column in source_columns
    ):
        raise ReportCalculationError("calculation_result_columns_invalid")
    if len({column.casefold() for column in source_columns}) != len(source_columns):
        raise ReportCalculationError("calculation_result_columns_ambiguous")
    if any(
        any(column not in row for column in source_columns)
        for row in source_rows
    ):
        raise ReportCalculationError("calculation_result_row_shape_invalid")
    # Apply changes to copies; publish only after every step succeeds.
    rows = [dict(row) for row in source_rows]
    columns = list(source_columns)

    normalized_steps = []
    warnings = []
    for step in steps:
        if not isinstance(step, dict):
            raise ReportCalculationError("calculation_step_invalid")
        if set(step) - {
            "output", "label", "operation", "column", "precision",
            "direction", "method",
        }:
            raise ReportCalculationError("calculation_step_fields_invalid")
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
        raw_precision = step.get("precision", 2)
        if isinstance(raw_precision, bool):
            raise ReportCalculationError("calculation_precision_invalid")
        if isinstance(raw_precision, int):
            precision = raw_precision
        elif isinstance(raw_precision, str) and raw_precision.isdigit():
            precision = int(raw_precision)
        else:
            raise ReportCalculationError("calculation_precision_invalid")
        if not 0 <= precision <= 8:
            raise ReportCalculationError("calculation_precision_out_of_range")

        if operation != "rank" and ("direction" in step or "method" in step):
            raise ReportCalculationError("calculation_rank_options_not_applicable")
        if operation == "rank" and "precision" in step:
            raise ReportCalculationError("calculation_precision_not_applicable")
        if operation == "percent_of_total":
            if result.get("truncated"):
                raise ReportCalculationError("percent_of_total_requires_complete_query_result")
            raw_values = [row.get(column) for row in rows]
            values = [None if raw is None else _decimal(raw) for raw in raw_values]
            if any(raw is not None and value is None
                   for raw, value in zip(raw_values, values, strict=True)):
                raise ReportCalculationError("percent_of_total_requires_numeric_column")
            try:
                total = sum((value for value in values if value is not None), Decimal(0))
            except DecimalException as exc:
                raise ReportCalculationError("calculation_numeric_precision_exceeded") from exc
            if total == 0:
                calculated = [None for _ in values]
                if any(value is not None for value in values):
                    warnings.append(f"{output}: denominator_is_zero")
            else:
                quantum = Decimal(1).scaleb(-precision)
                try:
                    calculated = [
                        None if value is None else _quantize(
                            (value / total) * Decimal(100), quantum
                        )
                        for value in values
                    ]
                except DecimalException as exc:
                    raise ReportCalculationError(
                        "calculation_numeric_precision_exceeded"
                    ) from exc
            for row, value in zip(rows, calculated, strict=True):
                row[output] = value

        elif operation == "rank":
            raw_values = [row.get(column) for row in rows]
            values = [None if raw is None else _decimal(raw) for raw in raw_values]
            if any(raw is not None and value is None
                   for raw, value in zip(raw_values, values, strict=True)):
                raise ReportCalculationError("rank_requires_numeric_column")
            direction = str(step.get("direction") or "desc").casefold()
            method = str(step.get("method") or "competition").casefold()
            if direction not in {"asc", "desc"} or method not in {"competition", "dense"}:
                raise ReportCalculationError("rank_options_invalid")
            ordered = sorted(
                {value for value in values if value is not None},
                reverse=(direction == "desc"),
            )
            ranks = {}
            non_null = [value for value in values if value is not None]
            for index, value in enumerate(ordered, start=1):
                ranks[value] = (
                    index if method == "dense"
                    else 1 + sum(1 for candidate in non_null if (
                        candidate > value if direction == "desc" else candidate < value
                    ))
                )
            for row, value in zip(rows, values, strict=True):
                row[output] = ranks.get(value) if value is not None else None

        elif operation == "round":
            raw_values = [row.get(column) for row in rows]
            values = [None if raw is None else _decimal(raw) for raw in raw_values]
            if any(raw is not None and value is None
                   for raw, value in zip(raw_values, values, strict=True)):
                raise ReportCalculationError("round_requires_numeric_column")
            quantum = Decimal(1).scaleb(-precision)
            for row, value in zip(rows, values, strict=True):
                row[output] = (
                    _quantize(value, quantum) if value is not None else None
                )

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
