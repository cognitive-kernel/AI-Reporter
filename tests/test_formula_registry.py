import pytest

from app.analysis.formula_registry import (
    FormulaDefinitionError, formula_fingerprint, parse_formula,
)


def test_formula_expression_is_parsed_and_bound_to_catalog_columns():
    result = parse_formula("[UnitPrice] * [Quantity]", ["UnitPrice", "Quantity"])
    assert result["referenced_columns"] == ["Quantity", "UnitPrice"]
    assert result["business_meaning_validated"] is False


@pytest.mark.parametrize("expression", [
    "SELECT Amount FROM Orders",
    "Amount + GETDATE()",
    "Amount + MissingColumn",
    "Amount",
    "Amount / (SELECT MAX(Amount) FROM Orders)",
])
def test_formula_rejects_sql_or_unknown_or_non_arithmetic_constructs(expression):
    with pytest.raises(FormulaDefinitionError):
        parse_formula(expression, ["Amount"])


def test_formula_fingerprint_changes_when_catalog_columns_change():
    first = {"catalog": {"objects": [{"schema_name": "dbo", "name": "T"}],
                         "columns": [{"schema_name": "dbo", "object_name": "T",
                                      "column_name": "Amount", "data_type": "decimal"}]}}
    second = {"catalog": {"objects": [{"schema_name": "dbo", "name": "T"}],
                          "columns": [{"schema_name": "dbo", "object_name": "T",
                                       "column_name": "Amount", "data_type": "int"}]}}
    assert formula_fingerprint(first) != formula_fingerprint(second)


def test_formula_allows_explicit_numeric_constants_but_rejects_string_literals():
    result = parse_formula("Amount * 1.09", ["Amount"])
    assert "1.09" in result["expression"]
    with pytest.raises(FormulaDefinitionError):
        parse_formula("Amount * '1.09'", ["Amount"])
