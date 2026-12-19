import json

from app.analysis.open_vocabulary_retrieval import (
    expand_question_terms,
    normalize_terms,
    rank_profile_tables_by_terms,
)


def test_normalize_terms_preserves_persian_and_deduplicates():
    assert normalize_terms(["لوله", "Pipe", "pipe", "", None]) == ["لوله", "pipe"]


def test_open_vocabulary_retrieval_finds_english_object_for_persian_question():
    profile = {
        "tables": [
            {
                "table_id": "T00001",
                "schema": "dbo",
                "table": "PipeRegister",
                "columns": [
                    {"column": "PipeCode", "semantic_tokens": ["pipe", "code"]},
                    {"column": "Diameter", "semantic_tokens": ["diameter"]},
                ],
            },
            {
                "table_id": "T00002",
                "schema": "dbo",
                "table": "Customer",
                "columns": [{"column": "CustomerName", "semantic_tokens": ["customer", "name"]}],
            },
        ]
    }

    result = rank_profile_tables_by_terms(profile, ["لوله", "pipe", "tube"])

    assert [item["table_id"] for item in result] == ["T00001"]
    evidence = result[0]["retrieval_evidence"]
    assert evidence["matched_table_terms"] == ["pipe"]
    assert evidence["live_validation_required"] is True
    assert evidence["model_output_used_as_vocabulary_only"] is True


def test_open_vocabulary_retrieval_splits_camel_case_object_names():
    profile = {"tables": [{
        "table_id": "T00004",
        "schema": "dbo",
        "table": "PipeRegister",
        "columns": [],
    }]}

    result = rank_profile_tables_by_terms(profile, ["pipe"])

    assert [item["table_id"] for item in result] == ["T00004"]


def test_open_vocabulary_retrieval_uses_allowlisted_sample_semantics():
    profile = {
        "tables": [{
            "table_id": "T00003",
            "schema": "dbo",
            "table": "X019",
            "columns": [{
                "column": "C7",
                "sample_value_semantics": {"matched_terms": {"inventory": ["pipe", "tube"]}},
            }],
        }]
    }

    result = rank_profile_tables_by_terms(profile, ["لوله", "pipe"])

    assert len(result) == 1
    assert result[0]["retrieval_evidence"]["matched_columns"][0]["matched_terms"] == ["pipe"]


def test_model_expansion_returns_terms_only_and_caps_vocabulary():
    class FakeOllama:
        def chat(self, model, messages, **kwargs):
            assert model == "qwen3:8b"
            assert "لوله" in messages[1]["content"]
            return json.dumps({"terms": ["لوله", "pipe", "tube", "pipe"]})

    assert expand_question_terms(FakeOllama(), "qwen3:8b", "لوله در کدام تیبل است؟") == [
        "لوله", "pipe", "tube"
    ]


def test_empty_expansion_does_not_rank_arbitrary_tables():
    profile = {"tables": [{
        "table_id": "T00001", "schema": "dbo", "table": "AnyTable",
        "columns": [{"column": "C1"}],
    }]}

    assert rank_profile_tables_by_terms(profile, ["موضوع ناشناخته"]) == []
