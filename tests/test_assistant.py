import pytest

from app.services.assistant import AssistantError, DatabaseAssistant


class FakeOllama:
    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, model, messages):
        return self.replies.pop(0)


class FakeCursor:
    description = [("id",)]

    def __init__(self):
        self.closed = False
        self.timeout = None

    def execute(self, sql):
        self.sql = sql

    def fetchmany(self, size):
        return [(7,)]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()
        self.cursor_called = False

    def cursor(self):
        self.cursor_called = True
        return self.fake_cursor


def _snapshot():
    return {"catalog": {
        "objects": [{"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"}],
        "columns": [{"schema_name": "dbo", "object_name": "Orders", "column_name": "id"}]
    }}


def test_assistant_generates_executes_and_summarizes_select():
    ollama = FakeOllama(['{"sql":"SELECT id FROM dbo.Orders","explanation":""}', "تعداد یک رکورد"])
    connection = FakeConnection()
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "Orders id", _snapshot()
    )
    assert result["answer"] == "تعداد یک رکورد"
    assert result["data"]["rows"] == [{"id": 7}]
    assert connection.cursor_called is True
    assert connection.fake_cursor.closed is True


def test_assistant_refusal_does_not_query_database():
    ollama = FakeOllama(['{"sql":null,"explanation":"Insufficient schema"}'])
    connection = FakeConnection()
    result = DatabaseAssistant(ollama, "local-model").answer(
        connection, "unknown object", _snapshot()
    )
    assert result["sql"] is None
    assert connection.cursor_called is False


def test_assistant_rejects_model_generated_mutation():
    ollama = FakeOllama(['{"sql":"DELETE FROM dbo.Orders","explanation":"bad"}'])
    connection = FakeConnection()
    with pytest.raises(AssistantError):
        DatabaseAssistant(ollama, "local-model").answer(
            connection, "delete orders", _snapshot()
        )
    assert connection.cursor_called is False
