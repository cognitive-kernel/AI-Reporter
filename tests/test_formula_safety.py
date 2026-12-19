import pytest

from app.analysis.formula_safety import (
    UnverifiedBusinessFormula,
    validate_aggregate_formula_safety,
)


def test_blocks_arithmetic_inside_aggregate_measure():
    with pytest.raises(
        UnverifiedBusinessFormula,
        match="aggregate_arithmetic_requires_confirmed_business_formula",
    ):
        validate_aggregate_formula_safety(
            "SELECT SUM(UnitPrice * Quantity) AS Total FROM dbo.OrderLine"
        )


def test_blocks_arithmetic_between_aggregate_measures():
    with pytest.raises(
        UnverifiedBusinessFormula,
        match="aggregate_arithmetic_requires_confirmed_business_formula",
    ):
        validate_aggregate_formula_safety(
            "SELECT SUM(SalesAmount) - SUM(CostAmount) AS Profit "
            "FROM dbo.FinancialRows"
        )


def test_allows_direct_aggregate_without_formula_arithmetic():
    result = validate_aggregate_formula_safety(
        "SELECT SUM(NetAmount) AS Total FROM dbo.Invoice"
    )

    assert result["safe"] is True


def test_database_independent_scalar_arithmetic_is_not_a_business_formula():
    result = validate_aggregate_formula_safety("SELECT 2 + 2 AS Answer")

    assert result["safe"] is True

@pytest.mark.parametrize("sql", [
    "SELECT SUM(Amount) AS Total FROM dbo.Orders "
    "HAVING SUM(Amount) / COUNT(*) > 100",
    "SELECT SUM(Amount) AS Total FROM dbo.Orders "
    "ORDER BY SUM(Amount) / COUNT(*) DESC",
])
def test_blocks_aggregate_arithmetic_in_having_and_order_by(sql):
    with pytest.raises(
        UnverifiedBusinessFormula,
        match="aggregate_arithmetic_requires_confirmed_business_formula",
    ):
        validate_aggregate_formula_safety(sql)



def test_approved_formula_allows_exact_aggregate_expression_for_matching_table():
    result = validate_aggregate_formula_safety(
        "SELECT SUM(UnitPrice * Quantity) AS Total FROM dbo.OrderLine",
        [{
            "schema_name": "dbo", "table_name": "OrderLine",
            "expression": "[UnitPrice] * [Quantity]",
        }],
    )
    assert result["safe"] is True
    assert result["approved_formula_count"] == 1


def test_approved_formula_does_not_authorize_another_table_or_expression():
    from app.analysis.formula_safety import UnverifiedBusinessFormula

    with pytest.raises(UnverifiedBusinessFormula):
        validate_aggregate_formula_safety(
            "SELECT SUM(UnitPrice * Quantity) AS Total FROM dbo.OtherLine",
            [{
                "schema_name": "dbo", "table_name": "OrderLine",
                "expression": "[UnitPrice] * [Quantity]",
            }],
        )

    with pytest.raises(UnverifiedBusinessFormula):
        validate_aggregate_formula_safety(
            "SELECT SUM(UnitPrice * Quantity * Discount) AS Total FROM dbo.OrderLine",
            [{
                "schema_name": "dbo", "table_name": "OrderLine",
                "expression": "[UnitPrice] * [Quantity]",
            }],
        )


def test_approved_row_formula_does_not_authorize_arithmetic_between_aggregates():
    from app.analysis.formula_safety import UnverifiedBusinessFormula

    with pytest.raises(UnverifiedBusinessFormula):
        validate_aggregate_formula_safety(
            "SELECT SUM(Revenue) - SUM(Cost) AS Profit FROM dbo.OrderLine",
            [{
                "schema_name": "dbo", "table_name": "OrderLine",
                "expression": "[UnitPrice] * [Quantity]",
            }],
        )


def test_approved_formula_does_not_authorize_unconfirmed_wrapper_function():
    with pytest.raises(UnverifiedBusinessFormula):
        validate_aggregate_formula_safety(
            "SELECT SUM(ROUND(UnitPrice * Quantity, 2)) AS Total FROM dbo.OrderLine",
            [{
                "schema_name": "dbo", "table_name": "OrderLine",
                "expression": "[UnitPrice] * [Quantity]",
            }],
        )
