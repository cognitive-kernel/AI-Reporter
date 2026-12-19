"""Compile approved business-rule DSL into bounded, parameterized T-SQL fragments.

This module deliberately does not execute SQL. It accepts only the normalized DSL,
binds identifiers to the current catalog, and fails closed on unsupported semantics.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from sqlglot import exp

from app.analysis.business_rule_dsl import (
    BusinessRuleDslError,
    validate_business_rule_dsl,
)


class BusinessRuleCompileError(ValueError):
    """Raised when a DSL rule cannot be compiled without guessing semantics."""


def _identifier(value: str) -> exp.Identifier:
    return exp.Identifier(this=value, quoted=True)


def _column(value: str) -> exp.Column:
    return exp.Column(this=_identifier(value))


def _number(value) -> exp.Literal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BusinessRuleCompileError("business_rule_numeric_literal_invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise BusinessRuleCompileError("business_rule_numeric_literal_invalid") from None
    if not number.is_finite():
        raise BusinessRuleCompileError("business_rule_numeric_literal_not_finite")
    return exp.Literal.number(format(number, "f"))


def _value(value, parameters: list):
    if isinstance(value, bool) or value is None:
        raise BusinessRuleCompileError("business_rule_literal_type_unsupported")
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str):
        if len(value) > 256:
            raise BusinessRuleCompileError("business_rule_literal_too_long")
        parameters.append(value)
        return exp.Placeholder()
    raise BusinessRuleCompileError("business_rule_literal_type_unsupported")


def _expression(node: dict, parameters: list) -> exp.Expression:
    op = node["op"]
    if op == "column":
        return _column(node["name"])
    if op == "number":
        return _number(node["value"])
    if op == "literal":
        return _value(node["value"], parameters)
    if op in {"add", "subtract", "multiply", "divide"}:
        left = _expression(node["left"], parameters)
        right = _expression(node["right"], parameters)
        kind = {
            "add": exp.Add, "subtract": exp.Sub, "multiply": exp.Mul,
            "divide": exp.Div,
        }[op]
        return kind(this=left, expression=right)
    if op == "case":
        branches = []
        for branch in node["branches"]:
            condition = _predicate(branch["when"], parameters)
            result = _expression(branch["then"], parameters)
            branches.append((condition, result))
        default = _expression(node["else"], parameters)
        case = exp.Case()
        for condition, result in branches:
            case = case.when(condition, result)
        return case.else_(default)
    raise BusinessRuleCompileError("business_rule_expression_operator_not_supported")


def _predicate(node: dict, parameters: list) -> exp.Expression:
    op = node["op"]
    if op in {"and", "or"}:
        items = [_predicate(item, parameters) for item in node["items"]]
        result = items[0]
        for item in items[1:]:
            result = (exp.And if op == "and" else exp.Or)(
                this=result, expression=item
            )
        return result
    if op == "not":
        return exp.Not(this=_predicate(node["item"], parameters))
    left = _expression(node["left"], parameters)
    if op == "in":
        values = [_operand(item, parameters) for item in node["right"]]
        return exp.In(this=left, expressions=values)
    right = _operand(node["right"], parameters)
    kind = {
        "eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "gte": exp.GTE,
        "lt": exp.LT, "lte": exp.LTE,
    }[op]
    return kind(this=left, expression=right)


def _operand(node, parameters: list):
    if isinstance(node, dict):
        return _expression(node, parameters)
    return _value(node, parameters)


def compile_business_rule(
    definition: dict,
    available_columns: dict[str, str] | list[str],
    *,
    catalog_objects: list[dict] | None = None,
    effective_date_range: tuple[str, str] | None = None,
) -> dict:
    """Compile a validated rule to quoted SQL fragments and ordered bind values.

    An effective-date rule requires an explicit half-open [start, end) range.
    No date window, unit conversion, currency conversion, or lifecycle ordering
    is inferred by this compiler.
    """
    try:
        normalized = validate_business_rule_dsl(definition, available_columns)
    except (BusinessRuleDslError, TypeError, ValueError) as exc:
        raise BusinessRuleCompileError(str(exc)) from exc

    scope = normalized["scope"]
    if catalog_objects is not None:
        matches = [
            item for item in catalog_objects
            if isinstance(item, dict)
            and str(item.get("schema_name") or "").casefold() == scope["schema"].casefold()
            and str(item.get("name") or item.get("table_name") or "").casefold()
                == scope["table"].casefold()
            and str(item.get("type") or item.get("object_type") or "table").casefold()
                in {"u", "user_table", "table"}
        ]
        if len(matches) != 1:
            raise BusinessRuleCompileError("business_rule_scope_not_a_unique_catalog_table")

    unit = normalized["unit"]["code"].strip().casefold()
    currency = normalized["currency"]["code"].strip().casefold()
    if unit in {"", "unspecified", "unknown"}:
        raise BusinessRuleCompileError("business_rule_unit_unverified")
    if currency in {"", "unspecified", "unknown"}:
        raise BusinessRuleCompileError("business_rule_currency_unverified")

    if normalized["effective_date"] and effective_date_range is None:
        raise BusinessRuleCompileError("business_rule_effective_date_range_required")
    if effective_date_range is not None:
        if not normalized["effective_date"]:
            raise BusinessRuleCompileError("effective_date_range_without_rule_column")
        if not isinstance(effective_date_range, (tuple, list)) or len(effective_date_range) != 2:
            raise BusinessRuleCompileError("business_rule_effective_date_range_invalid")
        start, end = effective_date_range
        if not all(isinstance(item, str) and item.strip() for item in (start, end)):
            raise BusinessRuleCompileError("business_rule_effective_date_range_invalid")
        parsed = []
        for boundary in (start, end):
            try:
                parsed.append(("datetime", datetime.fromisoformat(
                    boundary.replace("Z", "+00:00")
                )))
            except ValueError:
                try:
                    parsed.append(("date", date.fromisoformat(boundary)))
                except ValueError:
                    raise BusinessRuleCompileError(
                        "business_rule_effective_date_range_invalid"
                    ) from None
        try:
            if parsed[0][0] != parsed[1][0] or parsed[0][1] >= parsed[1][1]:
                raise BusinessRuleCompileError(
                    "business_rule_effective_date_range_must_be_increasing"
                )
        except TypeError:
            raise BusinessRuleCompileError(
                "business_rule_effective_date_range_timezone_mismatch"
            ) from None
        if normalized["effective_date"]["timezone"] == "unspecified":
            raise BusinessRuleCompileError("business_rule_effective_date_timezone_unverified")

    parameters: list = []
    measure = _expression(normalized["measure"], parameters)
    scale = _number(normalized["scale"])
    if Decimal(str(normalized["scale"])) != Decimal("1"):
        measure = exp.Mul(this=measure, expression=scale)

    predicates = [
        _predicate(condition, parameters)
        for condition in normalized["conditions"]
    ]
    status = normalized.get("status")
    if status:
        status_values = [
            _value(value, parameters) for value in status["included_values"]
        ]
        predicates.append(exp.In(
            this=_column(status["column"]), expressions=status_values
        ))

    if normalized.get("effective_date"):
        date_column = _column(normalized["effective_date"]["column"])
        parameters.extend([effective_date_range[0], effective_date_range[1]])
        predicates.extend([
            exp.GTE(this=date_column.copy(), expression=exp.Placeholder()),
            exp.LT(this=date_column.copy(), expression=exp.Placeholder()),
        ])

    where = None
    for predicate in predicates:
        where = predicate if where is None else exp.And(
            this=where, expression=predicate
        )

    table = exp.Table(
        this=_identifier(scope["table"]),
        db=_identifier(scope["schema"]),
    )
    return {
        "method": "catalog_bound_business_rule_compiler_v1",
        "scope": {
            "schema": scope["schema"],
            "table": scope["table"],
        },
        "table_sql": table.sql(dialect="tsql"),
        "measure_sql": measure.sql(dialect="tsql", pretty=False),
        "where_sql": where.sql(dialect="tsql", pretty=False) if where else None,
        "parameters": parameters,
        "parameter_count": len(parameters),
        "unit": normalized["unit"]["code"],
        "currency": normalized["currency"]["code"],
        "compiled_fragments_ready": True,
        "execution_ready": False,
        "business_meaning_validated": False,
        "limitations": [
            "Compilation does not prove business meaning or data quality.",
            "The caller must independently verify query grain, joins and aggregate semantics.",
            "The caller must bind parameters in the returned order.",
        ],
    }
