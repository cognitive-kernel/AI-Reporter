from tests.test_assistant import FakeConnection, FakeOllama, _snapshot

from app.services.assistant import DatabaseAssistant


def test_assistant_returns_only_valid_chart_columns():
    ollama = FakeOllama([
        '{"sql":"SELECT category, total FROM dbo.Report","explanation":"","chart":{"type":"bar","title":"Totals","x_key":"category","y_key":"total"}}',
        "گزارش آماده است"
    ])
    result = DatabaseAssistant(ollama, "local-model").answer(
        FakeConnection(), "گزارش ستونی", _snapshot()
    )
    # The fake cursor returns an integer under the id column, so the model's
    # nonexistent chart fields must be rejected instead of rendered.
    assert result["chart"] is None
