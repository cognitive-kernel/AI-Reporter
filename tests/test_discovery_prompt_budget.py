"""Regression tests for bounded, name-blind discovery prompts."""
import json

from app.services.assistant import DatabaseAssistant


def test_discovery_prompt_excludes_local_identity_mapping_and_fits_budget():
    prompt = {
        "question": "Find the concept represented by the sampled data.",
        "identity_mapping": {
            f"o{index:05d}": f"private_catalog_object_name_{index}"
            for index in range(12000)
        },
        "candidates": [
            {
                "table_id": f"t{index:05d}",
                "columns": [
                    {
                        "column_id": f"t{index:05d}:C{column:04d}",
                        "data_type": "nvarchar",
                        "sample_value_semantics": {"observed_tokens": ["opaque"]},
                    }
                    for column in range(1, 17)
                ],
            }
            for index in range(24)
        ],
        "relationship_graph": [],
    }

    encoded = DatabaseAssistant._fit_discovery_prompt(prompt, max_chars=16000)
    payload = json.loads(encoded)

    assert len(encoded) <= 16000
    assert payload["question"] == prompt["question"]
    assert payload["candidates"]
    assert "identity_mapping" not in payload
    assert "private_catalog_object_name_0" not in encoded
