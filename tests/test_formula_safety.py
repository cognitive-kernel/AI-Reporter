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

