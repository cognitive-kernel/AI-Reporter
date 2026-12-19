"""Validated, explicitly approved per-row business formula definitions."""
import sqlglot
from sqlglot import exp


class FormulaDefinitionError(ValueError):
    """Raised when a proposed formula is not a safe, catalog-backed expression."""


_ALLOWED = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Column, exp.Identifier, exp.Paren, exp.Literal)


def parse_formula(expression, available_columns):
    """Parse a bounded arithmetic expression and verify every column against a table."""
    raw = str(expression or "").strip()
    if not raw or len(raw) > 1000:
        raise FormulaDefinitionError("formula_expression_must_contain_1_to_1000_chars")
    try:
        parsed = sqlglot.parse_one(raw, read="tsql")
    except (sqlglot.errors.ParseError, ValueError) as exc:
        raise FormulaDefinitionError("formula_expression_parse_failed") from exc
    if isinstance(parsed, (exp.Select, exp.Subquery)) or any(
        isinstance(node, (exp.Func, exp.Subquery, exp.Select,
                          exp.Table, exp.Window, exp.Command))
        or (isinstance(node, exp.Literal) and node.is_string)
        for node in parsed.walk()
    ):
        raise FormulaDefinitionError("formula_expression_contains_unsupported_construct")
    if any(not isinstance(node, _ALLOWED) for node in parsed.walk()):
        raise FormulaDefinitionError("formula_expression_contains_unsupported_operator")
    columns = [node for node in parsed.find_all(exp.Column)]
    if not columns:
        raise FormulaDefinitionError("formula_expression_has_no_columns")
    if any(node.table for node in columns):
        raise FormulaDefinitionError("formula_expression_must_use_unqualified_columns")
    available = {str(item).casefold() for item in (available_columns or [])}
    referenced = {str(node.name).casefold() for node in columns}
    missing = sorted(referenced - available)
    if missing:
        raise FormulaDefinitionError("formula_references_unknown_columns")
    if not any(isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod))
               for node in parsed.walk()):
        raise FormulaDefinitionError("formula_expression_must_contain_arithmetic")
    return {
        "expression": parsed.sql(dialect="tsql", pretty=False),
        "referenced_columns": sorted({str(node.name) for node in columns}),
        "method": "catalog_backed_arithmetic_formula_v1",
        "business_meaning_validated": False,
    }


def formula_fingerprint(snapshot):
    """Stable fingerprint for the table/column catalog relevant to formula scope."""
    import hashlib
    import json

    catalog = (snapshot or {}).get("catalog", {})
    objects = sorted(
        (str(row.get("schema_name") or "").casefold(),
         str(row.get("name") or row.get("table_name") or "").casefold())
        for row in (catalog.get("objects") or []) + (catalog.get("table_details") or [])
        if isinstance(row, dict)
    )
    columns = sorted(
        (str(row.get("schema_name") or "").casefold(),
         str(row.get("object_name") or "").casefold(),
         str(row.get("column_name") or "").casefold(),
         str(row.get("data_type") or "").casefold())
        for row in (catalog.get("columns") or []) if isinstance(row, dict)
    )
    payload = json.dumps({"objects": sorted(set(objects)), "columns": columns},
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
