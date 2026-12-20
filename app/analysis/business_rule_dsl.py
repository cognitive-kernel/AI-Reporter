"""Versioned, fail-closed DSL for multi-criteria business measures.

The DSL is declarative data, never executable SQL. Validation binds every column
reference to one table's current catalog and keeps units/currency explicit.
"""
from __future__ import annotations

import math
import re
from typing import Any

DSL_VERSION = 1
MAX_NODES = 128
MAX_DEPTH = 16
MAX_CONDITIONS = 32
_ALLOWED_EXPR_OPS = {"add", "subtract", "multiply", "divide"}
_ALLOWED_PREDICATES = {"eq", "ne", "gt", "gte", "lt", "lte", "in"}
_ALLOWED_LOGICAL = {"and", "or", "not"}
_DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset"}
_TEXT_TYPES = {"char", "nchar", "varchar", "nvarchar", "text", "ntext"}
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#@]{0,127}$")


class BusinessRuleDslError(ValueError):
    """Raised when a declarative business rule is invalid or unsafe."""


def _fail(code: str) -> None:
    raise BusinessRuleDslError(code)


def _identifier(value: Any, code: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        _fail(code)
    return value


def _walk_expression(node: Any, columns: dict[str, str], depth: int, budget: list[int]) -> dict:
    budget[0] += 1
    if budget[0] > MAX_NODES or depth > MAX_DEPTH:
        _fail("business_rule_dsl_complexity_limit_exceeded")
    if not isinstance(node, dict):
        _fail("business_rule_expression_must_be_an_object")
    op = node.get("op")
    if op == "column":
        name = _identifier(node.get("name"), "business_rule_invalid_column_identifier")
        key = name.casefold()
        if key not in columns:
            _fail("business_rule_references_unknown_column")
        return {"op": "column", "name": name}
    if op == "number":
        value = node.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            _fail("business_rule_numeric_literal_required")
        return {"op": "number", "value": value}
    if op == "literal":
        value = node.get("value")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            _fail("business_rule_literal_value_invalid")
        if isinstance(value, float) and not math.isfinite(value):
            _fail("business_rule_numeric_literal_must_be_finite")
        if isinstance(value, str) and len(value) > 256:
            _fail("business_rule_text_literal_too_long")
        return {"op": "literal", "value": value}
    if op in _ALLOWED_EXPR_OPS:
        return {
            "op": op,
            "left": _walk_expression(node.get("left"), columns, depth + 1, budget),
            "right": _walk_expression(node.get("right"), columns, depth + 1, budget),
        }
    if op == "case":
        branches = node.get("branches")
        if not isinstance(branches, list) or not 1 <= len(branches) <= MAX_CONDITIONS:
            _fail("business_rule_case_branch_count_invalid")
        normalized = []
        for branch in branches:
            if not isinstance(branch, dict):
                _fail("business_rule_case_branch_invalid")
            normalized.append({
                "when": _walk_predicate(branch.get("when"), columns, depth + 1, budget),
                "then": _walk_expression(branch.get("then"), columns, depth + 1, budget),
            })
        return {
            "op": "case",
            "branches": normalized,
            "else": _walk_expression(node.get("else"), columns, depth + 1, budget),
        }
    _fail("business_rule_expression_operator_not_allowed")


def _walk_operand(node: Any, columns: dict[str, str], depth: int, budget: list[int]) -> dict:
    if isinstance(node, dict):
        return _walk_expression(node, columns, depth + 1, budget)
    if isinstance(node, (str, int, float)) and not isinstance(node, bool):
        if isinstance(node, float) and not math.isfinite(node):
            _fail("business_rule_numeric_literal_must_be_finite")
        if isinstance(node, str) and len(node) > 256:
            _fail("business_rule_text_literal_too_long")
        return {"op": "literal", "value": node}
    _fail("business_rule_predicate_operand_invalid")


def _walk_predicate(node: Any, columns: dict[str, str], depth: int, budget: list[int]) -> dict:
    budget[0] += 1
    if budget[0] > MAX_NODES or depth > MAX_DEPTH:
        _fail("business_rule_dsl_complexity_limit_exceeded")
    if not isinstance(node, dict):
        _fail("business_rule_predicate_must_be_an_object")
    op = node.get("op")
    if op in {"and", "or"}:
        items = node.get("items")
        if not isinstance(items, list) or not 2 <= len(items) <= MAX_CONDITIONS:
            _fail("business_rule_logical_operand_count_invalid")
        return {"op": op, "items": [
            _walk_predicate(item, columns, depth + 1, budget) for item in items
        ]}
    if op == "not":
        return {"op": "not", "item": _walk_predicate(node.get("item"), columns, depth + 1, budget)}
    if op in _ALLOWED_PREDICATES:
        left = _walk_operand(node.get("left"), columns, depth, budget)
        right = node.get("right")
        if op == "in":
            if not isinstance(right, list) or not 1 <= len(right) <= MAX_CONDITIONS:
                _fail("business_rule_in_values_invalid")
            normalized_right = [
                _walk_operand(item, columns, depth, budget) for item in right
            ]
        else:
            normalized_right = _walk_operand(right, columns, depth, budget)
        return {"op": op, "left": left, "right": normalized_right}
    _fail("business_rule_predicate_operator_not_allowed")


def validate_business_rule_dsl(
    definition: dict,
    available_columns: dict[str, str] | list[str],
) -> dict:
    """Validate a multi-criteria measure against one table's catalog metadata."""
    if not isinstance(definition, dict):
        _fail("business_rule_definition_must_be_an_object")
    if definition.get("dsl_version") != DSL_VERSION:
        _fail("business_rule_dsl_version_unsupported")
    scope = definition.get("scope")
    if not isinstance(scope, dict):
        _fail("business_rule_scope_required")
    schema = _identifier(scope.get("schema"), "business_rule_schema_identifier_invalid")
    table = _identifier(scope.get("table"), "business_rule_table_identifier_invalid")
    if isinstance(available_columns, dict):
        columns = {_identifier(k, "business_rule_invalid_column_identifier").casefold():
                   str(v).casefold() for k, v in available_columns.items()}
        display_names = {k.casefold(): k for k in available_columns}
    elif isinstance(available_columns, list):
        columns = {_identifier(k, "business_rule_invalid_column_identifier").casefold(): ""
                   for k in available_columns}
        display_names = {k.casefold(): k for k in available_columns}
    else:
        _fail("business_rule_catalog_columns_invalid")

    budget = [0]
    measure = _walk_expression(definition.get("measure"), columns, 0, budget)
    conditions = definition.get("conditions", [])
    if not isinstance(conditions, list) or len(conditions) > MAX_CONDITIONS:
        _fail("business_rule_condition_count_invalid")
    normalized_conditions = [
        _walk_predicate(item, columns, 0, budget) for item in conditions
    ]

    effective_date = definition.get("effective_date")
    normalized_date = None
    if effective_date is not None:
        if not isinstance(effective_date, dict):
            _fail("business_rule_effective_date_invalid")
        date_column = _identifier(effective_date.get("column"), "business_rule_effective_date_column_invalid")
        date_type = columns.get(date_column.casefold())
        if date_column.casefold() not in columns:
            _fail("business_rule_effective_date_column_unknown")
        if date_type and date_type not in _DATE_TYPES:
            _fail("business_rule_effective_date_column_not_temporal")
        normalized_date = {
            "column": display_names[date_column.casefold()],
            "interval": "half_open",
            "timezone": str(effective_date.get("timezone") or "unspecified")[:64],
        }

    status_rule = definition.get("status")
    normalized_status = None
    if status_rule is not None:
        if not isinstance(status_rule, dict):
            _fail("business_rule_status_invalid")
        status_column = _identifier(status_rule.get("column"), "business_rule_status_column_invalid")
        if status_column.casefold() not in columns:
            _fail("business_rule_status_column_unknown")
        status_type = columns[status_column.casefold()]
        if status_type and status_type not in _TEXT_TYPES:
            _fail("business_rule_status_column_not_text")
        values = status_rule.get("included_values")
        if not isinstance(values, list) or not 1 <= len(values) <= MAX_CONDITIONS:
            _fail("business_rule_status_values_invalid")
        if any(not isinstance(value, str) or not value.strip() or len(value) > 128 for value in values):
            _fail("business_rule_status_value_invalid")
        normalized_status = {
            "column": display_names[status_column.casefold()],
            "included_values": list(dict.fromkeys(value.strip() for value in values)),
            "transition_order_validated": False,
        }

    unit = definition.get("unit")
    currency = definition.get("currency")
    if (not isinstance(unit, dict) or not isinstance(unit.get("code"), str)
            or not unit["code"].strip() or len(unit["code"].strip()) > 64):
        _fail("business_rule_unit_required")
    if (not isinstance(currency, dict) or not isinstance(currency.get("code"), str)
            or not currency["code"].strip() or len(currency["code"].strip()) > 16):
        _fail("business_rule_currency_required")
    if currency.get("conversion_policy", "none") != "none":
        _fail("business_rule_currency_conversion_not_supported")
    scale = definition.get("scale", "1")
    if (not isinstance(scale, (str, int, float)) or isinstance(scale, bool)
            or (isinstance(scale, float) and not math.isfinite(scale))
            or (isinstance(scale, str) and (not scale.strip() or len(scale) > 64))):
        _fail("business_rule_scale_invalid")

    return {
        "dsl_version": DSL_VERSION,
        "method": "catalog_bound_business_rule_dsl_v1",
        "scope": {"schema": schema, "table": table},
        "measure": measure,
        "conditions": normalized_conditions,
        "effective_date": normalized_date,
        "status": normalized_status,
        "unit": {"code": unit["code"].strip()[:64]},
        "currency": {"code": currency["code"].strip()[:16], "conversion_policy": "none"},
        "scale": str(scale),
        "business_meaning_validated": False,
        "execution_ready": False,
        "warnings": [
            "DSL validation does not prove business meaning.",
            "Currency conversion and status transition ordering are not inferred.",
        ],
    }
