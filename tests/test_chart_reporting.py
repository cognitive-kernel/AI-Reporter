from app.services.assistant import DatabaseAssistant


class FakeOllama:
    def __init__(self):
        self.replies = [
            '{"sql":"SELECT category, total FROM dbo.Report","explanation":"","chart":{"type":"bar","title":"Totals","x_key":"category","y_key":"total"}}',
            "گزارش آماده است"
        ]

    def chat(self, model, messages, response_format=None):
        return self.replies.pop(0)


class FakeCursor:
    description = [("category",), ("total",)]

    def execute(self, sql):
        self.sql = sql

    def fetchmany(self, size):
        return [("A", 12), ("B", 8)]

    def close(self):
        pass


class FakeConnection:
    def cursor(self):
        return FakeCursor()


def test_assistant_returns_validated_chart_specification():
    snapshot = {"catalog": {
        "objects": [{"schema_name": "dbo", "name": "Report", "type_desc": "USER_TABLE"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "Report", "column_name": "category"},
            {"schema_name": "dbo", "object_name": "Report", "column_name": "total"}
        ]
    }}
    result = DatabaseAssistant(FakeOllama(), "local-model").answer(
        FakeConnection(), "گزارش ستونی", snapshot
    )
    assert result["chart"] == {
        "type": "bar", "title": "Totals", "x_key": "category", "y_key": "total"
    }
    assert len(result["data"]["rows"]) == 2
