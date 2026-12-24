import json

from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.assistant import DatabaseAssistant


class FakeOllama:
    def __init__(self, snapshot):
        self.catalog = OpaqueCatalog(snapshot)
        self.replies = [
            '{"sql":"SELECT category, total FROM dbo.Report","explanation":"","chart":{"type":"bar","title":"Totals","x_key":"category","y_key":"total"}}',
            "گزارش آماده است"
        ]

    def chat(self, model, messages, response_format=None, **kwargs):
        if any(
            message.get("role") == "system"
            and "You are the question planner" in message.get("content", "")
            for message in messages
        ):
            return json.dumps({
                "action": "data_report",
                "confidence": 0.99,
                "semantic_operation": "unknown",
                "required_aggregates": [],
                "catalog_request": None,
                "search_stored_values": False,
                "include_document_lifecycle": False,
                "clarifying_question": "",
                "rationale": "Selected from scanned database evidence.",
            })
        reply = self.replies.pop(0)
        try:
            payload = json.loads(reply)
        except json.JSONDecodeError:
            return reply
        if isinstance(payload.get("sql"), str):
            payload["sql"] = self.catalog.anonymize(payload["sql"])
        chart = payload.get("chart")
        if isinstance(chart, dict):
            for key in ("x_key", "y_key"):
                if isinstance(chart.get(key), str):
                    chart[key] = self.catalog.anonymize(chart[key])
        return json.dumps(payload, ensure_ascii=False)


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
    result = DatabaseAssistant(FakeOllama(snapshot), "local-model").answer(
        FakeConnection(), "گزارش ستونی", snapshot
    )
    assert result["chart"] == {
        "type": "bar", "title": "Totals", "x_key": "category", "y_key": "total"
    }
    assert len(result["data"]["rows"]) == 2


def test_chart_validator_rejects_incompatible_chart_types_and_truncated_data():
    assert DatabaseAssistant._validated_chart(
        {"type": "line", "x_key": "category", "y_key": "total"},
        {"columns": ["category", "total"], "rows": [
            {"category": "A", "total": 1}, {"category": "B", "total": 2},
        ]},
    ) is None
    assert DatabaseAssistant._validated_chart(
        {"type": "bar", "x_key": "day", "y_key": "total"},
        {"columns": ["day", "total"], "rows": [
            {"day": f"Category{i}", "total": i} for i in range(13)
        ]},
    ) is None
    assert DatabaseAssistant._validated_chart(
        {"type": "bar", "x_key": "category", "y_key": "total"},
        {"columns": ["category", "total"], "rows": [
            {"category": "A", "total": 1}, {"category": "B", "total": 2},
        ], "truncated": True},
    ) is None


def test_chart_validator_accepts_date_line_and_numeric_scatter():
    line = DatabaseAssistant._validated_chart(
        {"type": "line", "x_key": "day", "y_key": "total"},
        {"columns": ["day", "total"], "rows": [
            {"day": "2026-12-15", "total": 1},
            {"day": "2026-12-16", "total": 2},
        ]},
    )
    scatter = DatabaseAssistant._validated_chart(
        {"type": "scatter", "x_key": "x", "y_key": "y"},
        {"columns": ["x", "y"], "rows": [
            {"x": 1, "y": 2}, {"x": 3, "y": 4},
        ]},
    )
    assert line["type"] == "line"
    assert scatter["type"] == "scatter"


def test_catalog_composer_preserves_upstream_truncation_and_limits_prompt_rows():
    from app.services.answer_composer import AnswerComposer

    captured = {}

    class FakeOpaqueCatalog:
        @staticmethod
        def restore_text(value):
            return value

    def fake_chat(_catalog, _question, _model, messages, max_output_tokens):
        captured["content"] = messages[-1]["content"]
        captured["max_output_tokens"] = max_output_tokens
        return "خلاصه کاتالوگ"

    result = {
        "columns": ["object_id"],
        "rows": [{"object_id": index} for index in range(30)],
        "prompt_rows_included": 30,
        "prompt_rows_truncated": True,
    }
    answer = AnswerComposer().compose_catalog(
        fake_chat, FakeOpaqueCatalog(), "فهرست اشیا", "test-model", result,
    )

    payload_text = captured["content"].split("Saved catalog result JSON: ", 1)[1]
    payload = json.loads(payload_text)
    assert answer == "خلاصه کاتالوگ"
    assert len(payload["rows"]) == 30
    assert payload["prompt_rows_included"] == 30
    assert payload["prompt_rows_truncated"] is True
