import pytest

from app.security import ReadOnlySqlError, validate_read_only_query


@pytest.mark.parametrize("sql", ["SELECT name FROM sys.tables",
    "WITH cte AS (SELECT 1 AS n) SELECT n FROM cte", "SELECT TOP (5) * FROM dbo.items",
    "SELECT 'use exec openrowset' AS harmless_text"])
def test_accepts_select(sql):
    assert validate_read_only_query(sql)


@pytest.mark.parametrize("sql", ["DELETE FROM dbo.items", "UPDATE dbo.items SET x=1",
    "INSERT INTO dbo.items(x) VALUES(1)", "DROP TABLE dbo.items",
    "SELECT * INTO dbo.copy FROM dbo.items", "SELECT 1; SELECT 2",
    "EXEC sys.sp_help", "SELECT * FROM OPENROWSET('x','y','z') AS r",
    "SELECT NEXT VALUE FOR dbo.seq", "BEGIN TRANSACTION", "DBCC CHECKDB",
    "SELECT * FROM OtherDb.dbo.Customers"])
def test_rejects_non_select(sql):
    with pytest.raises(ReadOnlySqlError):
        validate_read_only_query(sql)


def test_rejects_empty():
    with pytest.raises(ReadOnlySqlError):
        validate_read_only_query("")


def test_rejects_schema_qualified_user_defined_scalar_function():
    with pytest.raises(ReadOnlySqlError, match="schema-qualified SQL functions"):
        validate_read_only_query(
            "SELECT dbo.CalculateMargin(o.total) FROM dbo.Orders AS o"
        )
