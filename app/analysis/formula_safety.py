"""Fail-closed validation for formula-derived aggregate measures."""
import sqlglot
from sqlglot import exp


class UnverifiedBusinessFormula(ValueError):
    """Raised when aggregate arithmetic lacks an explicitly approved formula."""


_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def _canonical(expression):
    return expression.sql(dialect="tsql", normalize=True, pretty=False)


def _inside_aggregate(node):
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.AggFunc):
            return True
        if isinstance(parent, exp.Select):
            return False
        parent = parent.parent
    return False


def _top_level_aggregate_arithmetic(expression):
    result = []
    for node in expression.walk():
        if not isinstance(node, _ARITHMETIC) or not _inside_aggregate(node):
            continue
        parent = node.parent
        nested = False
        while parent is not None and not isinstance(parent, exp.AggFunc):
            if isinstance(parent, _ARITHMETIC):
                nested = True
                break
            parent = parent.parent
        if not nested:
            result.append(node)
    return result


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
                formula_nodes = _top_level_aggregate_arithmetic(expression)
                if (
                    not formula_nodes
                    or any(_canonical(node) not in allowed for node in formula_nodes)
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
