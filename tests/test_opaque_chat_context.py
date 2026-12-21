from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.assistant import DatabaseAssistant


class CaptureOllama:
    def __init__(self):
        self.messages = None

    def chat(self, model, messages, **kwargs):
        self.messages = messages
        return "{}"


def test_assistant_sanitizes_user_context_before_ollama_and_preserves_question():
    snapshot = {
        "catalog": {
            "objects": [
                {"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"}
            ],
            "columns": [
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "amount"}
            ],
        }
    }
    ollama = CaptureOllama()
    assistant = DatabaseAssistant(ollama, "test-model")
    catalog = OpaqueCatalog(snapshot)
    question = "show Orders"
    assistant._chat_name_blind(
        catalog,
        question,
        "test-model",
        [
            {"role": "system", "content": "Use only opaque identifiers."},
            {
                "role": "user",
                "content": (
                    "Catalog evidence: dbo.Orders has column amount. "
                    "Question: " + question
                ),
            },
        ],
    )

    system_message, user_message = ollama.messages
    assert system_message["content"] == "Use only opaque identifiers."
    assert "dbo" not in user_message["content"]
    assert "Orders has column amount" not in user_message["content"]
    assert "show Orders" in user_message["content"]
    assert "O" in user_message["content"]
