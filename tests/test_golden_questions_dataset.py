import json
from pathlib import Path


def test_golden_dataset_includes_bilingual_generic_sql_server_object_questions():
    dataset = json.loads(
        (Path(__file__).parent / "fixtures" / "golden_questions.fa.json").read_text(
            encoding="utf-8"
        )
    )
    cases = dataset["cases"]
    object_cases = [
        item for item in cases if item.get("expected_catalog_collection")
    ]

    assert dataset["version"] == "1.1"
    assert len(cases) == 62
    assert len({item["id"] for item in cases}) == len(cases)
    assert {item["language"] for item in object_cases} == {"fa", "en"}
    assert {
        item["expected_catalog_collection"] for item in object_cases
    } >= {
        "views", "objects", "procedure_result_columns",
        "function_signatures", "schemas", "dependencies",
    }
