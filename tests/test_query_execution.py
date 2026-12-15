from app.sqlserver.query import execute_select


class FakeCursor:
    description = [("id",), ("name",)]

    def __init__(self):
        self.timeout = None
        self.closed = False
        self.sql = None

    def execute(self, sql):
        self.sql = sql

    def fetchmany(self, size):
        assert size == 3
        return [(1, "one"), (2, "two"), (3, "three")]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def cursor(self):
        return self.fake_cursor


def test_query_execution_limits_rows_and_closes_cursor():
    connection = FakeConnection()
    result = execute_select(connection, "SELECT id, name FROM dbo.items", max_rows=2, timeout=7)
    assert result["row_count"] == 2
    assert result["truncated"] is True
    assert result["rows"] == [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}]
    assert connection.fake_cursor.timeout == 7
    assert connection.fake_cursor.closed is True
