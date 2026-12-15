from datetime import datetime
from app.analysis.data_profiler import DataProfiler


class FakeCursor:
    description = [("created",), ("amount",), ("secret",)]

    def __init__(self):
        self.sql = []
        self.closed = False

    def execute(self, query):
        self.sql.append(query)
        assert query.lstrip().upper().startswith("SELECT TOP")
        assert "UPDATE" not in query.upper()
        assert "[secret]" not in query

    def fetchmany(self, size):
        return [(datetime(2025, 1, 1), 1250, "private-value")]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()

    def cursor(self):
        return self.fake_cursor


def test_profiles_actual_values_without_returning_raw_cells_or_sensitive_columns():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "x", "table_name": "opaque_1",
                           "approximate_row_count": 12}],
        "columns": [
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "created",
             "data_type": "datetime2"},
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "amount",
             "data_type": "decimal"},
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "secret",
             "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    assert result["profiled_table_count"] == 1
    assert "date_field" in result["candidates"][0]["signals"]
    assert "numeric_measure" in result["candidates"][0]["signals"]
    assert result["raw_values_disclosed"] is False
    assert "private-value" not in repr(result)
    assert "[secret]" not in connection.fake_cursor.sql[0]
    assert connection.fake_cursor.closed is True


def test_profiles_tables_even_when_names_have_no_business_keywords():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "z", "table_name": "t_908"}],
        "columns": [{"schema_name": "z", "object_name": "t_908",
                     "column_name": "c_1", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    assert result["table_identity_map"][result["candidates"][0]["table_id"]]["table"] == "t_908"
    assert "numeric_measure" in result["candidates"][0]["signals"]
