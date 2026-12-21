from app.analysis.opaque_catalog import OpaqueCatalog
from app.services.assistant import DatabaseAssistant


class CaptureOllama:
    def __init__(self):
        self.messages = None

    def chat(self, model, messages, **kwargs):
        self.messages = messages
        return "ok"


def test_every_dynamic_model_message_is_scrubbed_of_catalog_identifiers():
    snapshot = {
        "catalog": {
            "database": {"name": "private_database"},
            "table_details": [
                {"schema_name": "private_schema", "table_name": "X_TABLE_91"}
            ],
            "columns": [
                {
                    "schema_name": "private_schema",
                    "object_name": "X_TABLE_91",
                    "column_name": "C_FIELD_27",
                }
            ],
        }
    }
    client = CaptureOllama()
    assistant = DatabaseAssistant.__new__(DatabaseAssistant)
    assistant.ollama = client
    catalog = OpaqueCatalog(snapshot)
    messages = [
        {"role": "system", "content": "Static instruction: analyze evidence."},
        {
            "role": "user",
            "content": {
                "schema_name": "private_schema",
                "table_name": "X_TABLE_91",
                "column_name": "C_FIELD_27",
                "database": "private_database",
                "question": "Inspect private_schema.X_TABLE_91.C_FIELD_27",
            },
        },
    ]

    assert assistant._chat_name_blind(
        catalog, "question", "test-model", messages
    ) == "ok"

    sent = repr(client.messages)
    for identifier in (
        "private_database",
        "private_schema",
        "X_TABLE_91",
        "C_FIELD_27",
    ):
        assert identifier not in sent
    assert client.messages[0]["content"] == "Static instruction: analyze evidence."
    assert client.messages[1]["role"] == "user"
