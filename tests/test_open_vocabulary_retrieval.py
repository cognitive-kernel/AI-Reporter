import json

from app.analysis.open_vocabulary_retrieval import (
    expand_question_terms,
    normalize_terms,
    rank_profile_tables_by_terms,
)


def test_normalize_terms_preserves_persian_and_deduplicates():
    assert normalize_terms(["لوله", "Pipe", "pipe", "", None]) == ["لوله", "pipe"]


def test_open_vocabulary_retrieval_never_matches_object_names():
    profile = {
        "tables": [{
            "table_id": "T00001",
            "schema": "dbo",
            "table": "PipeRegister",
            "semantic_tokens": ["pipe", "register"],
            "columns": [
                {"column": "PipeCode", "semantic_tokens": ["pipe", "code"]},
                {"column": "Diameter", "semantic_tokens": ["diameter"]},
            ],
        }]
    }

    assert rank_profile_tables_by_terms(profile, ["لوله", "pipe", "tube"]) == []


def test_open_vocabulary_retrieval_matches_only_explicit_profiled_value_evidence():
    profile = {
        "tables": [{
            "table_id": "T00003",
            "schema": "dbo",
            "table": "X019",
            "columns": [{
                "column": "C7",
                "sample_value_semantics": {
                    "matched_terms": {"arbitrary_concept": ["pipe", "tube"]},
                },
            }],
        }]
    }

    result = rank_profile_tables_by_terms(profile, ["لوله", "pipe"])

    assert len(result) == 1
    evidence = result[0]["retrieval_evidence"]
    assert evidence["matched_columns"][0]["matched_terms"] == ["pipe"]
    assert evidence["object_names_used_as_evidence"] is False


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


def test_retrieval_uses_tokens_derived_from_actual_values_not_object_names():
    profile = {
        "tables": [{
            "table_id": "T00421",
            "schema": "s_01",
            "table": "x_908",
            "columns": [{
                "column": "c_17",
                "sample_value_semantics": {
                    "observed_tokens": ["approved", "pending"],
                    "observed_token_frequencies": {
                        "approved": 9, "pending": 4,
                    },
                },
            }],
        }]
    }

    result = rank_profile_tables_by_terms(profile, ["approved"])

    assert len(result) == 1
    assert result[0]["table"] == "x_908"
    assert result[0]["retrieval_evidence"]["matched_query_terms"] == ["approved"]
    assert result[0]["retrieval_evidence"]["object_names_used_as_evidence"] is False
