"""Compile approved business-rule DSL into bounded, parameterized T-SQL fragments.

This module deliberately does not execute SQL. It accepts only the normalized DSL,
binds identifiers to the current catalog, and fails closed on unsupported semantics.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import sqlglot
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
        matches = {
            (
                str(item.get("schema_name") or "").casefold(),
                str(item.get("name") or item.get("table_name") or "").casefold(),
            )
            for item in catalog_objects
            if isinstance(item, dict)
            and str(item.get("schema_name") or "").casefold() == scope["schema"].casefold()
            and str(item.get("name") or item.get("table_name") or "").casefold()
                == scope["table"].casefold()
            and str(
                item.get("type") or item.get("object_type")
                or item.get("type_desc") or "table"
            ).casefold() in {"u", "user_table", "table"}
        }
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



def _canonical_ast(
    node: exp.Expression,
    *,
    table_aliases: dict[str, tuple[str, str]] | None = None,
    scope: dict | None = None,
) -> str:
    """Canonicalize identifiers without erasing cross-table column lineage."""
    normalized = node.copy()
    table_aliases = table_aliases or {}
    scope = scope or {}
    for column in normalized.find_all(exp.Column):
        identifier = column.this
        if isinstance(identifier, exp.Identifier):
            identifier.set("this", str(identifier.this).casefold())
            identifier.set("quoted", False)

        qualifier = str(column.table or "").casefold()
        if qualifier:
            resolved = table_aliases.get(qualifier)
            if resolved:
                schema_name, table_name = resolved
                if (
                    str(schema_name).casefold() == str(scope.get("schema", "")).casefold()
                    and str(table_name).casefold() == str(scope.get("table", "")).casefold()
                ):
                    column.set("table", None)
                    column.set("db", None)
                    column.set("catalog", None)
                else:
                    column.set("table", table_name.casefold())
                    column.set("db", schema_name.casefold())
                    column.set("catalog", None)
            else:
                column.set("table", qualifier)
                column.set("db", str(column.db or "").casefold() or None)
                column.set("catalog", str(column.catalog or "").casefold() or None)
    return normalized.sql(dialect="tsql", normalize=True, pretty=False)


def _ordered_placeholders(node: exp.Expression) -> list[exp.Placeholder]:
    placeholders = list(node.find_all(exp.Placeholder))
    indexed = list(enumerate(placeholders))
    indexed.sort(key=lambda pair: (
        pair[1].meta.get("start")
        if isinstance(pair[1].meta.get("start"), int) else pair[0],
        pair[0],
    ))
    return [placeholder for _, placeholder in indexed]


def _bind_ast_parameters(node: exp.Expression, parameters: list) -> exp.Expression:
    result = node.copy()
    placeholders = _ordered_placeholders(result)
    if len(placeholders) != len(parameters):
        raise BusinessRuleCompileError("business_rule_query_parameter_count_mismatch")
    for placeholder, value in zip(placeholders, parameters, strict=True):
        if value is None:
            replacement = exp.Null()
        elif isinstance(value, bool):
            replacement = exp.Boolean(this=value)
        elif isinstance(value, str):
            replacement = exp.Literal.string(value)
        elif isinstance(value, (int, float)):
            replacement = _number(value)
        else:
            raise BusinessRuleCompileError("business_rule_query_parameter_type_unsupported")
        placeholder.replace(replacement)
    return result


def _flatten_conjunction(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.And):
        return (
            _flatten_conjunction(node.this)
            + _flatten_conjunction(node.expression)
        )
    return [node]


def validate_query_uses_business_rule(
    sql: str,
    parameters: list,
    compiled_rule: dict,
    *,
    require_filters: bool = True,
) -> dict:
    """Validate rule scope/measure and, by default, all mandatory predicates."""
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise BusinessRuleCompileError("business_rule_query_parse_failed") from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise BusinessRuleCompileError("business_rule_query_must_be_one_select")

    statement = _bind_ast_parameters(statements[0], parameters)
    scope = compiled_rule["scope"]
    matching_selects = []
    for select in statement.find_all(exp.Select):
        tables = [
            table for table in select.find_all(exp.Table)
            if str(table.name).casefold() == scope["table"].casefold()
            and str(table.db or "").casefold() == scope["schema"].casefold()
        ]
        if len(tables) > 1:
            raise BusinessRuleCompileError("business_rule_query_scope_is_repeated")
        if tables:
            matching_selects.append(select)
    if len(matching_selects) != 1:
        raise BusinessRuleCompileError("business_rule_query_scope_mismatch")

    select = matching_selects[0]
    table_aliases = {}
    for table in select.find_all(exp.Table):
        alias = table.args.get("alias")
        alias_name = str(alias.this.name if alias and alias.this else table.name)
        identity = (str(table.db or ""), str(table.name or ""))
        for candidate_name in {alias_name.casefold(), str(table.name).casefold()}:
            if (
                candidate_name in table_aliases
                and table_aliases[candidate_name] != identity
            ):
                raise BusinessRuleCompileError(
                    "business_rule_query_table_alias_is_ambiguous"
                )
            table_aliases[candidate_name] = identity

    expected_measure = sqlglot.parse_one(
        compiled_rule["measure_sql"], read="tsql"
    )
    measure_key = _canonical_ast(expected_measure)
    aggregate_nodes = list(select.find_all(exp.AggFunc))
    has_join = bool(list(select.find_all(exp.Join)))
    if aggregate_nodes:
        measure_matches = False
        for aggregate in aggregate_nodes:
            argument = aggregate.args.get("this")
            if argument is None:
                continue
            if _canonical_ast(
                argument, table_aliases=table_aliases, scope=scope
            ) != measure_key:
                continue
            if has_join and any(
                not column.table for column in argument.find_all(exp.Column)
            ):
                raise BusinessRuleCompileError(
                    "business_rule_query_unqualified_measure_with_join"
                )
            measure_matches = True
            break
    else:
        measure_matches = False
        for node in select.walk():
            if not isinstance(node, exp.Expression):
                continue
            if _canonical_ast(
                node, table_aliases=table_aliases, scope=scope
            ) != measure_key:
                continue
            if has_join and any(
                not column.table for column in node.find_all(exp.Column)
            ):
                raise BusinessRuleCompileError(
                    "business_rule_query_unqualified_measure_with_join"
                )
            measure_matches = True
            break
    if not measure_matches:
        raise BusinessRuleCompileError("business_rule_query_measure_mismatch")

    expected_where_sql = compiled_rule.get("where_sql")
    if expected_where_sql and require_filters:
        expected_where = sqlglot.parse_one(expected_where_sql, read="tsql")
        expected_where = _bind_ast_parameters(
            expected_where, compiled_rule.get("parameters", [])
        )
        expected_terms = [
            _canonical_ast(item) for item in _flatten_conjunction(expected_where)
        ]
        actual_where = select.args.get("where")
        if actual_where is None:
            raise BusinessRuleCompileError("business_rule_query_required_filter_missing")
        if has_join and any(
            not column.table
            for column in actual_where.this.find_all(exp.Column)
        ):
            raise BusinessRuleCompileError(
                "business_rule_query_unqualified_filter_with_join"
            )
        actual_terms = [
            _canonical_ast(
                item, table_aliases=table_aliases, scope=scope
            )
            for item in _flatten_conjunction(actual_where.this)
        ]
        remaining = list(actual_terms)
        for expected in expected_terms:
            if expected not in remaining:
                raise BusinessRuleCompileError(
                    "business_rule_query_required_filter_mismatch"
                )
            remaining.remove(expected)

    return {
        "valid": True,
        "method": "compiled_business_rule_query_conformance_v1",
        "scope": dict(scope),
        "measure_validated": True,
        "required_filters_validated": bool(not expected_where_sql or require_filters),
        "extra_filters_allowed": True,
    }
