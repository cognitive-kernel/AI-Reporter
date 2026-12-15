import pytest

from app.services.assistant import AssistantError, DatabaseAssistant


def test_parses_json():
    assert DatabaseAssistant._parse('{"sql":"SELECT 1","explanation":"ok"}')["sql"] == "SELECT 1"


def test_parses_fenced_json():
    assert DatabaseAssistant._parse('```json\n{"sql":"SELECT 1"}\n```')["sql"] == "SELECT 1"


def test_rejects_non_json():
    with pytest.raises(AssistantError):
        DatabaseAssistant._parse("not json")
