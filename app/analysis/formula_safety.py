"""Fail-closed validation for formula-derived aggregate measures.

SQL syntax can prove that arithmetic exists, but it cannot prove the business
meaning of the operands. Until a formula is explicitly confirmed, aggregate
arithmetic is treated as an unresolved business rule.
"""
import sqlglot
from sqlglot import exp


class UnverifiedBusinessFormula(ValueError):
    """Raised when an aggregate query contains an unverified arithmetic formula."""


_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)


def validate_aggregate_formula_safety(sql):
    """Reject arithmetic inside or around aggregate measures pending rule evidence."""
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item]
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise UnverifiedBusinessFormula("aggregate_formula_sql_parse_failed") from exc

    for statement in statements:
        for select in statement.find_all(exp.Select):
            has_aggregate = any(
                True for expression in select.expressions
                for _ in expression.find_all(exp.AggFunc)
            )
            if not has_aggregate:
                continue
            if any(
                True
                for expression in select.expressions
                for arithmetic_type in _ARITHMETIC
                for _ in expression.find_all(arithmetic_type)
            ):
                raise UnverifiedBusinessFormula(
                    "aggregate_arithmetic_requires_confirmed_business_formula"
                )

    return {
        "safe": True,
        "method": "aggregate_formula_evidence_gate_v1",
        "scope": "aggregate_selects_with_arithmetic",
    }
