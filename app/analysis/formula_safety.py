"""Fail-closed validation for formula-derived aggregate measures."""
import sqlglot
from sqlglot import exp


class UnverifiedBusinessFormula(ValueError):
    """Raised when aggregate arithmetic lacks an explicitly approved formula."""


_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def _canonical(expression):
    normalized = expression.copy()
    for column in normalized.find_all(exp.Column):
        identifier = column.this
        if isinstance(identifier, exp.Identifier):
            identifier.set("this", str(identifier.this).casefold())
            identifier.set("quoted", False)
        column.set("table", None)
        column.set("db", None)
        column.set("catalog", None)
    return normalized.sql(dialect="tsql", normalize=True, pretty=False)


def _inside_aggregate(node):
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.AggFunc):
            return True
        if isinstance(parent, exp.Select):
            return False
        parent = parent.parent
    return False


def _unwrap_parentheses(expression):
    while isinstance(expression, exp.Paren):
        expression = expression.this
    return expression


def _aggregate_formula_arguments(expression):
    arguments = []
    for aggregate in expression.find_all(exp.AggFunc):
        if any(
            True for kind in _ARITHMETIC for _ in aggregate.find_all(kind)
        ):
            argument = aggregate.args.get("this")
            if argument is not None:
                arguments.append(_unwrap_parentheses(argument))
    return arguments


def _matching_formula_expressions(statement, approved_formulas):
    tables = {
        (str(table.db or "").casefold(), str(table.name or "").casefold())
        for table in statement.find_all(exp.Table)
    }
    allowed = set()
    for formula in approved_formulas or []:
        if not isinstance(formula, dict):
            continue
        identity = (
            str(formula.get("schema_name") or "").casefold(),
            str(formula.get("table_name") or "").casefold(),
        )
        if identity in tables and formula.get("expression"):
            try:
                parsed = sqlglot.parse_one(str(formula["expression"]), read="tsql")
            except (sqlglot.errors.ParseError, ValueError):
                continue
            allowed.add(_canonical(parsed))
    return allowed


def validate_aggregate_formula_safety(sql, approved_formulas=None):
    """Allow only exact, table-scoped, user-confirmed per-row formulas in aggregates."""
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise UnverifiedBusinessFormula("aggregate_formula_sql_parse_failed") from exc

    for statement in statements:
        allowed = _matching_formula_expressions(statement, approved_formulas)
        for select in statement.find_all(exp.Select):
            expressions = list(select.expressions)
            expressions.extend(
                expression for key in ("having", "order")
                if (expression := select.args.get(key)) is not None
            )
            for expression in expressions:
                has_aggregate = any(
                    True for _ in expression.find_all(exp.AggFunc)
                )
                arithmetic = [
                    node for kind in _ARITHMETIC for node in expression.find_all(kind)
                ]
                if not has_aggregate or not arithmetic:
                    continue
                aggregate_arguments = _aggregate_formula_arguments(expression)
                if (
                    not aggregate_arguments
                    or any(_canonical(node) not in allowed for node in aggregate_arguments)
                    or any(not _inside_aggregate(node) for node in arithmetic)
                ):
                    raise UnverifiedBusinessFormula(
                        "aggregate_arithmetic_requires_confirmed_business_formula"
                    )

    return {
        "safe": True,
        "method": "aggregate_formula_evidence_gate_v2",
        "approved_formula_count": len(approved_formulas or []),
        "scope": "exact_table_scoped_user_confirmed_aggregate_arithmetic",
    }
