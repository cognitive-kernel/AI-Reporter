from datetime import datetime, timezone

import pytest

from app.analysis.answer_provenance import build_answer_provenance


def test_provenance_records_database_sql_execution_and_referenced_objects():
    result = build_answer_provenance(
        """
        WITH totals AS (
            SELECT i.CustomerID, SUM(i.TotalAmount) AS total_amount
            FROM dbo.Invoice AS i
            GROUP BY i.CustomerID
        )
        SELECT c.CustomerName, t.total_amount
        FROM dbo.Customer AS c
        JOIN totals AS t ON t.CustomerID = c.CustomerID
        """,
        {
            "source": {"host": "sql01", "port": 1433, "database": "Sales"},
        },
        snapshot_id=17,
        result={
            "row_count": 4,
            "truncated": False,
            "columns": ["CustomerName", "total_amount"],
        },
        executed_at=datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc),
    )

    assert result["source"] == {
        "host": "sql01", "port": 1433, "database": "Sales"
    }
    assert result["snapshot_id"] == 17
    assert result["executed_at"] == "2026-12-16T05:00:00+00:00"
    assert result["execution"]["row_count"] == 4
    assert result["execution"]["returned_columns"] == [
        "CustomerName", "total_amount"
    ]
    assert {item["table"] for item in result["tables"]} == {
        "Invoice", "Customer"
    }
    assert "totals" not in {item["table"] for item in result["tables"]}
    assert "CustomerID" in {item["column"] for item in result["columns"]}
    assert result["sql"].lstrip().startswith("WITH")


@pytest.mark.parametrize("sql", ["", "UPDATE dbo.T SET x = 1", "SELECT 1; SELECT 2"])
def test_provenance_rejects_empty_non_query_and_multi_statement_sql(sql):
    with pytest.raises(ValueError):
        build_answer_provenance(sql, {})

def test_provenance_records_actual_bound_parameter_count():
    result = build_answer_provenance(
        "SELECT amount FROM dbo.transactions WHERE posted_at >= ? AND status = ?",
        {"source": {"host": "sql01", "port": 1433, "database": "Finance"}},
        result={"row_count": 2, "columns": ["amount"], "truncated": False},
        parameter_count=2,
    )

    assert result["execution"]["parameter_count"] == 2


@pytest.mark.parametrize("parameter_count", [-1, True, 1.5, "2"])
def test_provenance_rejects_invalid_parameter_count(parameter_count):
    with pytest.raises(ValueError, match="parameter_count"):
        build_answer_provenance(
            "SELECT 1",
            {},
            parameter_count=parameter_count,
        )

