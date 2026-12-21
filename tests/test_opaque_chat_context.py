from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.assistant import DatabaseAssistant


class CaptureOllama:
    def __init__(self):
        self.messages = None

    def chat(self, model, messages, **kwargs):
        self.messages = messages
        return "{}"


def test_assistant_sanitizes_catalog_identifiers_in_all_non_system_messages():
    snapshot = {
        "catalog": {
            "objects": [
                {"schema_name": "dbo", "name": "Orders", "type_desc": "USER_TABLE"},
                {"schema_name": "dbo", "name": "content", "type_desc": "USER_TABLE"}
            ],
            "columns": [
                {"schema_name": "dbo", "object_name": "Orders", "column_name": "amount"},
                {"schema_name": "dbo", "object_name": "content", "column_name": "role"}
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
            {"role": "assistant", "content": "Previous context referenced Orders.amount and content.role."},
        ],
    )

    system_message, user_message, assistant_message = ollama.messages
    assert system_message["content"] == "Use only opaque identifiers."
    assert "dbo" not in user_message["content"]
    assert "Orders has column amount" not in user_message["content"]
    assert "Orders" not in user_message["content"]
    assert "amount" not in user_message["content"]
    assert "show" in user_message["content"]
    assert "O" in user_message["content"]
    assert "Orders" not in assistant_message["content"]
    assert "amount" not in assistant_message["content"]
    assert "content" not in assistant_message["content"]
    assert "role" not in assistant_message["content"]
    assert assistant_message["role"] == "assistant"


def test_opaque_catalog_anonymizes_dictionary_keys_recursively():
    catalog = OpaqueCatalog({
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "Orders"}],
            "columns": [{
                "schema_name": "dbo", "object_name": "Orders", "column_name": "amount"
            }],
        }
    })

    sanitized = catalog.anonymize({"Orders": {"amount": "dbo.Orders"}})
    serialized = str(sanitized)
    assert "Orders" not in serialized
    assert "amount" not in serialized
    assert "dbo" not in serialized
