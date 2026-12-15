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
    result = DatabaseAssistant._answer_metadata_count(
        "این دیتابیس چند تیبل دارد؟", snapshot
    )
    assert result["data"]["table_count"] == 3
    assert "3" in result["answer"]


def test_sales_table_name_question_uses_catalog_without_llm():
    snapshot = {
        "catalog": {
            "objects": [
                {"schema_name": "SLS3", "name": "PriceList", "type": "U"},
                {"schema_name": "SLS3", "name": "Invoice", "type": "U"},
                {"schema_name": "dbo", "name": "Customers", "type": "U"},
                {"schema_name": "SLS3", "name": "SalesView", "type": "V"},
            ]
        }
    }
    result = DatabaseAssistant._answer_table_candidates(
        "تیبل فروش اسمش چیه؟", snapshot
    )
    assert result is not None
    assert result["data"]["candidates"] == ["SLS3.Invoice", "SLS3.PriceList"]
    assert result["sql"] is None


def test_table_name_handler_ignores_unrelated_questions():
    assert DatabaseAssistant._answer_table_candidates(
        "تعداد جدول‌ها چقدر است؟", {"catalog": {"objects": []}}
    ) is None
