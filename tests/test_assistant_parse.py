import pytest

from app.services.assistant import AssistantError, DatabaseAssistant


def test_parses_json():
    assert DatabaseAssistant._parse('{"sql":"SELECT 1","explanation":"ok"}')["sql"] == "SELECT 1"


def test_parses_fenced_json():
    assert DatabaseAssistant._parse('```json\n{"sql":"SELECT 1"}\n```')["sql"] == "SELECT 1"


def test_rejects_non_json():
    with pytest.raises(AssistantError):
        DatabaseAssistant._parse("not json")

def test_parses_json_after_qwen_think_block():
    raw = '<think>Let me reason through the request.</think>\\n{"sql":"SELECT 1","explanation":"ok"}'
    assert DatabaseAssistant._parse(raw)["sql"] == "SELECT 1"


def test_parses_json_after_leading_model_text():
    raw = 'Here is the requested result:\\n{"sql":"SELECT 1","explanation":"ok"}'
    assert DatabaseAssistant._parse(raw)["sql"] == "SELECT 1"



def test_metadata_table_count_uses_table_details():
    snapshot = {
        "catalog": {
            "objects": [
                {"type": "U", "is_ms_shipped": True},
                {"type": "V", "is_ms_shipped": False},
            ],
            "table_details": [
                {"schema_name": "dbo", "table_name": "TableA"},
                {"schema_name": "dbo", "table_name": "TableB"},
                {"schema_name": "SLS3", "table_name": "TableC"},
            ],
        }
    }
    from app.services.catalog_query import execute_catalog_query
    result = execute_catalog_query(
        {"collection": "tables", "operation": "count", "filters": {}, "limit": 20},
        snapshot,
    )
    assert result["data"]["count"] == 3
    assert "3" in result["answer"]


def test_sales_table_discovery_uses_model_selected_semantic_action():
    from app.services.question_planner import parse_question_plan

    plan = parse_question_plan({
        "action": "semantic_discovery",
        "confidence": 0.95,
        "semantic_operation": "lookup",
    })
    assert plan["action"] == "semantic_discovery"


def test_discovery_parser_accepts_qwen_think_block_and_json():
    raw = '<think>analysis</think>\\n{"role":"unknown","tables":[]}'
    assert DatabaseAssistant._parse_discovery(raw)["role"] == "unknown"


def test_discovery_parser_rejects_non_object_response():
    with pytest.raises(AssistantError):
        DatabaseAssistant._parse_discovery('["not", "an", "object"]')


def test_discovery_parser_rejects_missing_json():
    with pytest.raises(AssistantError):
        DatabaseAssistant._parse_discovery("No structured answer")
