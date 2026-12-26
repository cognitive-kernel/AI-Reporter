import json

from app.analysis.autonomous_concept_discovery import (
    _stable_inference_batches,
    concept_inference_batch_key,
    concept_inference_checkpoint_keys,
    discover_open_vocabulary_concepts,
)


class CaptureOllama:
    base_url = "http://127.0.0.1:11434"

    def __init__(self, response):
        self.response = response
        self.messages = []
        self.options = []

    def chat(self, model, messages, **kwargs):
        self.messages.append(messages)
        self.options.append(kwargs)
        return self.response


def _profile():
    return {
        "tables": [
            {
                "table_id": "T00001",
                "schema": "secret_schema",
                "table": "SecretLedger",
                "sampled_rows": 32,
                "approximate_row_count": 900,
                "column_count": 2,
                "relationship_count": 1,
                "columns": [
                    {
                        "column": "AmountX",
                        "data_type": "decimal",
                        "sample_non_null_count": 32,
                        "sample_null_ratio": 0.0,
                        "sample_distinct_count": 21,
                        "sample_distinct_ratio": 0.65,
                        "sample_min": 1.0,
                        "sample_max": 950.0,
                        "sample_mean": 240.0,
                    },
                    {
                        "column": "PrivatePersonName",
                        "data_type": "SecretAliasType",
                        "sample_non_null_count": 32,
                        "sample_null_ratio": 0.0,
                        "sample_distinct_count": 4,
                        "sample_distinct_ratio": 0.125,
                        "sample_value_semantics": {
                            "observed_tokens": ["pending"],
                            "value_shape": {
                                "pattern_counts": {"text": 32},
                                "distinct_ratio": 0.125,
                            },
                        },
                    },
                ],
            }
        ],
        "data_relationships": {"relationships": []},
    }


def test_scan_time_inference_uses_free_form_concepts_and_only_opaque_references():
    response = {
        "hypotheses": [{
            "concept": "unfamiliar operational record stream",
            "table_id": "T00001",
            "column_ids": ["T00001:C0001", "T00001:C0002"],
            "reason": "The observed distribution and categorical evidence support this possibility.",
            "confidence": "medium",
            "evidence_requirements": ["compare with an independent record source"],
            "alternative_interpretations": ["could represent a different event family"],
            "validation_plan": {
                "checks": [{
                    "column_id": "T00001:C0001",
                    "metric": "nonnull_ratio",
                    "operator": "gte",
                    "value": 0.9,
                }]
            },
        }]
    }
    client = CaptureOllama(json.dumps(response))
    result = discover_open_vocabulary_concepts(_profile(), client, "test-model")

    sent = json.dumps(client.messages, ensure_ascii=False)
    assert "SecretLedger" not in sent
    assert "secret_schema" not in sent
    assert "AmountX" not in sent
    assert "PrivatePersonName" not in sent
    assert "SecretAliasType" not in sent
    assert "user_defined_or_unknown" in sent
    assert "unfamiliar operational record stream" not in sent
    assert "pending" in sent
    assert "T00001:C0001" in sent
    assert result["hypothesis_count"] == 1
    assert result["hypotheses"][0]["concept"] == "unfamiliar operational record stream"
    assert result["concepts"]["unfamiliar operational record stream"][0]["column_ids"] == [
        "T00001:C0001", "T00001:C0002"
    ]
    assert result["concepts"]["unfamiliar operational record stream"][0]["validation_plan"]["checks"]
    assert result["hypotheses"][0]["validated_business_meaning"] is False
    assert result["raw_values_disclosed"] is False


def test_scan_time_inference_rejects_unknown_table_and_column_references():
    response = {
        "hypotheses": [{
            "concept": "unsupported concept",
            "table_id": "T404",
            "column_ids": ["T404:C0001"],
            "reason": "not grounded",
        }]
    }
    result = discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps(response)), "test-model"
    )
    assert result["hypotheses"] == []
    assert result["concepts"] == {}
    assert result["status"] == "failed"
    assert result["raw_hypothesis_count"] == 2
    assert result["rejected_hypothesis_count"] == 2
    assert result["rejection_reasons"]["unknown_table_id"] == 2
    assert result["rejected_only_batch_count"] == 1
    assert result["errors"] == [
        "ValueError: ollama_concept_response_hypotheses_rejected"
    ]


def test_scan_time_inference_reports_unavailable_without_model():
    result = discover_open_vocabulary_concepts(_profile(), None, None)
    assert result["status"] == "unavailable"
    assert result["hypothesis_count"] == 0


def test_scan_time_inference_marks_invalid_model_json_structure_as_failed():
    result = discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps({"items": []})), "test-model"
    )
    assert result["status"] == "failed"
    assert result["hypotheses"] == []
    assert result["errors"] == [
        "ValueError: ollama_concept_response_has_invalid_structure"
    ]



def test_scan_time_inference_covers_every_profiled_table_not_only_first_24():
    profile = {
        "tables": [
            {
                "table_id": f"T{index:05d}",
                "sampled_rows": 10,
                "approximate_row_count": 10,
                "columns": [{
                    "column": f"private_{index}",
                    "data_type": "int",
                    "sample_non_null_count": 10,
                    "sample_distinct_count": 5,
                    "sample_distinct_ratio": 0.5,
                }],
            }
            for index in range(1, 31)
        ],
        "data_relationships": {"relationships": []},
    }
    client = CaptureOllama(json.dumps({"hypotheses": []}))
    result = discover_open_vocabulary_concepts(profile, client, "test-model")

    assert result["candidate_table_count"] == 30
    assert result["attempted_batch_count"] == 5
    assert result["successful_batch_count"] == 5
    assert result["selection"]["analyzed_tables"] == 30
    assert result["selection"]["omitted_profiled_tables"] == 0
    assert result["selection"]["full_profile_coverage"] is True
    assert result["status"] == "completed"


def test_scan_time_inference_reports_explicit_batch_limit_as_partial_coverage():
    profile = {
        "tables": [
            {
                "table_id": f"T{index:05d}",
                "sampled_rows": 10,
                "columns": [{
                    "column": f"private_{index}",
                    "data_type": "int",
                    "sample_non_null_count": 10,
                }],
            }
            for index in range(1, 19)
        ],
        "data_relationships": {"relationships": []},
    }
    client = CaptureOllama(json.dumps({"hypotheses": []}))
    result = discover_open_vocabulary_concepts(
        profile, client, "test-model", max_batches=1
    )

    assert result["attempted_batch_count"] == 1
    assert result["selection"]["analyzed_tables"] == 6
    assert result["selection"]["omitted_profiled_tables"] == 12
    assert result["selection"]["full_profile_coverage"] is False
    assert result["status"] == "partial"


def test_scan_time_inference_emits_batch_progress_events():
    profile = {
        "tables": [
            {
                "table_id": f"T{index:05d}",
                "sampled_rows": 5,
                "columns": [{
                    "column": f"c_{index}",
                    "data_type": "int",
                    "sample_non_null_count": 5,
                    "sample_distinct_count": 3,
                    "sample_distinct_ratio": 0.6,
                }],
            }
            for index in range(1, 14)
        ],
        "data_relationships": {"relationships": []},
    }
    events = []
    client = CaptureOllama(json.dumps({"hypotheses": []}))
    result = discover_open_vocabulary_concepts(
        profile, client, "test-model", progress_callback=events.append
    )
    assert result["status"] == "completed"
    assert events[0]["total_tables"] == 13
    assert events[0]["completed_tables"] == 0
    assert events[-1]["completed_tables"] == 13
    assert events[-1]["completed_batches"] == 3
    assert events[-1]["hypothesis_count"] == 0


def test_scan_time_inference_reuses_completed_batch_checkpoint_without_model_call():
    client = CaptureOllama(json.dumps({"hypotheses": []}))
    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    first = discover_open_vocabulary_concepts(
        _profile(), client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert first["attempted_batch_count"] == 1
    assert len(client.messages) == 1

    second_client = CaptureOllama(json.dumps({"hypotheses": []}))
    second = discover_open_vocabulary_concepts(
        _profile(), second_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert second["attempted_batch_count"] == 0
    assert second["successful_batch_count"] == 1
    assert second_client.messages == []
    assert second["status"] == "completed"


def test_inference_progress_contains_human_readable_batch_events():
    events = []
    discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps({"hypotheses": []})), "test-model",
        progress_callback=events.append,
    )
    messages = [event.get("message", "") for event in events]
    assert any("آماده‌سازی شواهد" in message for message in messages)
    assert any("استنتاج مدل تکمیل شد" in message for message in messages)


def test_scan_time_inference_exposes_safe_value_error_code_in_live_event():
    events = []
    result = discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps({"items": []})), "test-model",
        progress_callback=events.append,
    )

    failed = next(event for event in events if event.get("event_type") == "batch_failed")
    assert "ValueError: ollama_concept_response_has_invalid_structure" in failed["message"]
    assert result["errors"] == [
        "ValueError: ollama_concept_response_has_invalid_structure"
    ]


def test_scan_time_inference_does_not_expose_unstructured_exception_text():
    class FailingOllama(CaptureOllama):
        def chat(self, model, messages, **kwargs):
            raise RuntimeError("sensitive server response")

    events = []
    result = discover_open_vocabulary_concepts(
        _profile(), FailingOllama(""), "test-model", progress_callback=events.append
    )

    failed = next(event for event in events if event.get("event_type") == "batch_failed")
    assert "sensitive server response" not in failed["message"]
    assert result["errors"] == ["RuntimeError"]


def test_concept_inference_uses_structured_json_schema():
    client = CaptureOllama(json.dumps({"hypotheses": []}))

    result = discover_open_vocabulary_concepts(_profile(), client, "test-model")

    assert result["status"] == "completed"
    schema = client.options[0]["response_format"]
    assert schema["type"] == "object"
    assert "hypotheses" in schema["required"]
    assert schema["properties"]["hypotheses"]["type"] == "array"


def test_concept_inference_retries_once_when_model_returns_invalid_structure():
    class RepairingOllama(CaptureOllama):
        def chat(self, model, messages, **kwargs):
            self.messages.append(messages)
            self.options.append(kwargs)
            return (
                json.dumps({"items": []})
                if len(self.messages) == 1
                else json.dumps({"hypotheses": []})
            )

    client = RepairingOllama("")
    events = []
    result = discover_open_vocabulary_concepts(
        _profile(), client, "test-model", progress_callback=events.append
    )

    assert result["status"] == "completed"
    assert len(client.messages) == 2
    assert any(event.get("event_type") == "batch_retry" for event in events)
    assert "top-level hypotheses array" in client.messages[1][-1]["content"]


def test_concept_inference_progress_reports_batch_duration_and_eta():
    events = []
    discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps({"hypotheses": []})),
        "test-model", progress_callback=events.append,
    )

    progress = next(event for event in events if event.get("event_type") == "batch_progress")
    assert progress["batch_duration_seconds"] >= 0
    assert progress["estimated_remaining_seconds"] == 0



def test_concept_inference_retries_an_empty_model_response():
    class EmptyThenValidOllama(CaptureOllama):
        def chat(self, model, messages, **kwargs):
            self.messages.append(messages)
            self.options.append(kwargs)
            return "" if len(self.messages) == 1 else json.dumps({"hypotheses": []})

    client = EmptyThenValidOllama("")
    result = discover_open_vocabulary_concepts(_profile(), client, "test-model")

    assert result["status"] == "completed"
    assert len(client.messages) == 2

def test_concept_inference_retries_truncated_ollama_output_with_larger_budget():
    class TruncatingOllama:
        base_url = "http://127.0.0.1:11434"

        def __init__(self):
            self.budgets = []

        def chat_with_metadata(self, model, messages, **kwargs):
            self.budgets.append(kwargs["max_output_tokens"])
            if len(self.budgets) == 1:
                return {
                    "content": '{"hypotheses":',
                    "done_reason": "length",
                    "prompt_eval_count": 7000,
                    "eval_count": 1024,
                }
            return {
                "content": json.dumps({"hypotheses": []}),
                "done_reason": "stop",
                "prompt_eval_count": 7000,
                "eval_count": 18,
            }

    client = TruncatingOllama()
    events = []
    result = discover_open_vocabulary_concepts(
        _profile(), client, "qwen3:8b", progress_callback=events.append
    )

    assert result["status"] == "completed"
    assert result["successful_batch_count"] == 1
    assert client.budgets == [512, 1024]
    retry = next(event for event in events if event.get("event_type") == "batch_retry")
    assert "ollama_concept_response_truncated_at_token_limit" in retry["message"]


def test_semantic_inference_batches_are_stable_when_tables_are_added_or_deleted():
    original = [{"table_id": f"T{index:05d}"} for index in range(1, 14)]
    original_batches = _stable_inference_batches(original)

    assert [key for key, _ in original_batches] == [
        "batch-000000", "batch-000001", "batch-000002"
    ]
    assert [[item["table_id"] for item in batch] for _, batch in original_batches] == [
        [f"T{index:05d}" for index in range(1, 7)],
        [f"T{index:05d}" for index in range(7, 13)],
        ["T00013"],
    ]

    with_new_table = [*original, {"table_id": "T00014"}]
    new_batches = _stable_inference_batches(with_new_table)
    assert [key for key, _ in new_batches[:2]] == [
        "batch-000000", "batch-000001"
    ]
    assert [[item["table_id"] for item in batch] for _, batch in new_batches] == [
        [f"T{index:05d}" for index in range(1, 7)],
        [f"T{index:05d}" for index in range(7, 13)],
        ["T00013", "T00014"],
    ]

    after_deletion = [item for item in original if item["table_id"] != "T00003"]
    deleted_batches = _stable_inference_batches(after_deletion)
    assert [key for key, _ in deleted_batches] == [
        "batch-000000", "batch-000001", "batch-000002"
    ]
    assert [[item["table_id"] for item in batch] for _, batch in deleted_batches] == [
        ["T00001", "T00002", "T00004", "T00005", "T00006"],
        [f"T{index:05d}" for index in range(7, 13)],
        ["T00013"],
    ]


def test_semantic_inference_batch_keys_use_fixed_table_id_ranges():
    assert concept_inference_batch_key("T00001") == "batch-000000"
    assert concept_inference_batch_key("T00006") == "batch-000000"
    assert concept_inference_batch_key("T00007") == "batch-000001"
    assert concept_inference_batch_key("T00013") == "batch-000002"
    assert concept_inference_batch_key("nonstandard-id").startswith("table-")


def test_semantic_inference_reuses_unchanged_batches_after_table_changes():
    def make_profile(count):
        return {
            "tables": [{
                "table_id": f"T{index:05d}",
                "sampled_rows": 10,
                "approximate_row_count": 10,
                "columns": [{
                    "column": f"column_{index}",
                    "data_type": "int",
                    "sample_non_null_count": 10,
                    "sample_distinct_count": 5,
                    "sample_distinct_ratio": 0.5,
                }],
            } for index in range(1, count + 1)],
            "data_relationships": {"relationships": []},
        }

    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    first = discover_open_vocabulary_concepts(
        make_profile(12), CaptureOllama(json.dumps({"hypotheses": []})),
        "test-model", checkpoint_load=load, checkpoint_save=save,
    )
    assert first["attempted_batch_count"] == 2
    assert set(saved) == {"batch-000000", "batch-000001"}

    expanded = make_profile(13)
    expanded_client = CaptureOllama(json.dumps({"hypotheses": []}))
    expanded_result = discover_open_vocabulary_concepts(
        expanded, expanded_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert expanded_result["attempted_batch_count"] == 1
    assert expanded_result["successful_batch_count"] == 3
    assert len(expanded_client.messages) == 1
    assert set(saved) == {"batch-000000", "batch-000001", "batch-000002"}

    changed = make_profile(13)
    changed["tables"][0]["columns"][0]["sample_non_null_count"] = 9
    changed_client = CaptureOllama(json.dumps({"hypotheses": []}))
    changed_result = discover_open_vocabulary_concepts(
        changed, changed_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert changed_result["attempted_batch_count"] == 1
    assert changed_result["successful_batch_count"] == 3
    assert len(changed_client.messages) == 1

    deleted = make_profile(13)
    deleted["tables"] = [
        item for item in deleted["tables"] if item["table_id"] != "T00003"
    ]
    deleted_client = CaptureOllama(json.dumps({"hypotheses": []}))
    deleted_result = discover_open_vocabulary_concepts(
        deleted, deleted_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert deleted_result["attempted_batch_count"] == 1
    assert deleted_result["successful_batch_count"] == 3
    assert len(deleted_client.messages) == 1


def test_inference_retries_hypotheses_with_invalid_references_and_reports_diagnostics():
    class RepairingReferencesOllama(CaptureOllama):
        def chat_with_metadata(self, model, messages, **kwargs):
            self.messages.append(messages)
            self.options.append(kwargs)
            content = (
                json.dumps({"hypotheses": [{
                    "concept": "ledger amount",
                    "table_id": "T404",
                    "column_ids": ["T404:C0001"],
                    "reason": "invalid table reference",
                }]})
                if len(self.messages) == 1 else
                json.dumps({"hypotheses": [{
                    "concept": "ledger amount",
                    "table_id": "T00001",
                    "column_ids": ["T00001:C0001"],
                    "reason": "observed numeric distribution",
                    "confidence": "medium",
                }]})
            )
            return {
                "content": content,
                "done_reason": "stop",
                "prompt_eval_count": 100 if len(self.messages) == 1 else 120,
                "eval_count": 50 if len(self.messages) == 1 else 60,
            }

    client = RepairingReferencesOllama("")
    events = []
    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    result = discover_open_vocabulary_concepts(
        _profile(), client, "test-model", progress_callback=events.append,
        checkpoint_load=load, checkpoint_save=save,
    )

    assert result["status"] == "completed"
    assert result["hypothesis_count"] == 1
    assert result["rejected_hypothesis_count"] == 1
    assert result["rejection_reasons"]["unknown_table_id"] == 1
    assert result["prompt_eval_token_count"] == 220
    assert result["response_eval_token_count"] == 110
    assert len(client.messages) == 2
    assert "unknown_table_id" in client.messages[1][-1]["content"]
    completed = next(
        event for event in events if event.get("event_type") == "batch_completed"
    )
    assert completed["accepted_hypothesis_count"] == 1
    assert completed["rejected_hypothesis_count"] == 1

    cached_client = CaptureOllama("")
    cached = discover_open_vocabulary_concepts(
        _profile(), cached_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert cached_client.messages == []
    assert cached["hypothesis_count"] == 1
    assert cached["raw_hypothesis_count"] == 2
    assert cached["rejected_hypothesis_count"] == 1
    assert cached["rejection_reasons"]["unknown_table_id"] == 1


def test_empty_hypothesis_array_is_distinguished_from_rejected_hypotheses():
    result = discover_open_vocabulary_concepts(
        _profile(), CaptureOllama(json.dumps({"hypotheses": []})), "test-model"
    )

    assert result["status"] == "completed"
    assert result["hypothesis_count"] == 0
    assert result["zero_hypothesis_batch_count"] == 1
    assert result["rejected_hypothesis_count"] == 0
    assert result["rejection_reasons"] == {}


def test_valid_hypotheses_are_kept_when_other_column_references_are_rejected():
    response = {"hypotheses": [{
        "concept": "ledger amount",
        "table_id": "T00001",
        "column_ids": ["T00001:C0001", "T00001:C9999"],
        "reason": "one valid and one unknown column reference",
    }]}
    client = CaptureOllama(json.dumps(response))
    result = discover_open_vocabulary_concepts(_profile(), client, "test-model")

    assert result["status"] == "completed"
    assert result["hypothesis_count"] == 1
    assert result["hypotheses"][0]["column_ids"] == ["T00001:C0001"]
    assert result["rejected_hypothesis_count"] == 1
    assert result["rejection_reasons"]["unknown_column_id"] == 1
    assert len(client.messages) == 1


def _two_table_profile():
    profile = _profile()
    second = json.loads(json.dumps(profile["tables"][0]))
    second["table_id"] = "T00002"
    profile["tables"].append(second)
    return profile


def test_truncated_multi_table_inference_splits_into_smaller_checkpointed_children():
    class AdaptiveOllama:
        base_url = "http://127.0.0.1:11434"

        def __init__(self):
            self.table_calls = []

        def chat_with_metadata(self, model, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            table_ids = [item["table_id"] for item in payload["evidence"]["tables"]]
            self.table_calls.append(tuple(table_ids))
            if len(table_ids) > 1:
                return {
                    "content": '{"hypotheses":',
                    "done_reason": "length",
                    "prompt_eval_count": 100,
                    "eval_count": kwargs["max_output_tokens"],
                }
            return {
                "content": json.dumps({"hypotheses": []}),
                "done_reason": "stop",
                "prompt_eval_count": 40,
                "eval_count": 8,
            }

    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    client = AdaptiveOllama()
    result = discover_open_vocabulary_concepts(
        _two_table_profile(), client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )

    assert result["status"] == "completed"
    assert result["successful_batch_count"] == 1
    assert client.table_calls.count(("T00001", "T00002")) == 2
    assert ("T00001",) in client.table_calls
    assert ("T00002",) in client.table_calls
    assert "batch-000000/split-01/batch-000000" in saved
    assert "batch-000000/split-02/batch-000000" in saved
    assert "batch-000000" in saved

    resumed_client = AdaptiveOllama()
    resumed = discover_open_vocabulary_concepts(
        _two_table_profile(), resumed_client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert resumed["status"] == "completed"
    assert resumed_client.table_calls == []



def test_rejected_multi_table_inference_splits_into_smaller_checkpointed_children():
    class RejectingBatchOllama:
        base_url = "http://127.0.0.1:11434"

        def __init__(self):
            self.table_calls = []

        def chat_with_metadata(self, model, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            tables = payload["evidence"]["tables"]
            table_ids = tuple(item["table_id"] for item in tables)
            self.table_calls.append(table_ids)
            if len(tables) > 1:
                response = {
                    "hypotheses": [{
                        "concept": "unsupported",
                        "table_id": "T404",
                        "column_ids": ["T404:C0001"],
                        "reason": "unknown reference",
                        "confidence": "low",
                    }]
                }
            else:
                table = tables[0]
                column_ids = [column["column_id"] for column in table["columns"][:1]]
                response = {
                    "hypotheses": [{
                        "concept": "observed record",
                        "table_id": table["table_id"],
                        "column_ids": column_ids,
                        "reason": "valid single-table evidence",
                        "confidence": "medium",
                    }]
                }
            return {
                "content": json.dumps(response),
                "done_reason": "stop",
                "prompt_eval_count": 40,
                "eval_count": 20,
            }

    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    client = RejectingBatchOllama()
    result = discover_open_vocabulary_concepts(
        _two_table_profile(), client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )

    assert result["status"] == "completed"
    assert result["successful_batch_count"] == 1
    assert len(result["hypotheses"]) == 2
    assert client.table_calls.count(("T00001", "T00002")) == 2
    assert ("T00001",) in client.table_calls
    assert ("T00002",) in client.table_calls
    assert "batch-000000/split-01/batch-000000" in saved
    assert "batch-000000/split-02/batch-000000" in saved


def test_adaptive_split_resume_reuses_completed_child_after_sibling_failure():
    class InterruptedChildOllama:
        base_url = "http://127.0.0.1:11434"

        def __init__(self):
            self.calls_by_table = {}

        def chat_with_metadata(self, model, messages, **kwargs):
            payload = json.loads(messages[1]["content"])
            table_ids = tuple(item["table_id"] for item in payload["evidence"]["tables"])
            if len(table_ids) > 1:
                return {
                    "content": '{"hypotheses":',
                    "done_reason": "length",
                    "prompt_eval_count": 100,
                    "eval_count": kwargs["max_output_tokens"],
                }
            table_id = table_ids[0]
            self.calls_by_table[table_id] = self.calls_by_table.get(table_id, 0) + 1
            if table_id == "T00002" and self.calls_by_table[table_id] == 1:
                raise RuntimeError("simulated interruption")
            return {
                "content": json.dumps({"hypotheses": []}),
                "done_reason": "stop",
                "prompt_eval_count": 40,
                "eval_count": 8,
            }

    saved = {}

    def load(unit_key, fingerprint):
        entry = saved.get(unit_key)
        return entry[1] if entry and entry[0] == fingerprint else None

    def save(unit_key, fingerprint, payload):
        saved[unit_key] = (fingerprint, payload)

    client = InterruptedChildOllama()
    first = discover_open_vocabulary_concepts(
        _two_table_profile(), client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert first["status"] == "failed"
    assert client.calls_by_table == {"T00001": 1, "T00002": 1}

    second = discover_open_vocabulary_concepts(
        _two_table_profile(), client, "test-model",
        checkpoint_load=load, checkpoint_save=save,
    )
    assert second["status"] == "completed"
    assert client.calls_by_table == {"T00001": 1, "T00002": 2}


def test_adaptive_checkpoint_key_invalidation_covers_nested_split_levels():
    keys = set(concept_inference_checkpoint_keys("T00001"))
    base = "batch-000000"
    assert base in keys
    assert f"{base}/split-01/{base}" in keys
    assert f"{base}/split-01/{base}/split-02/{base}" in keys
    assert f"{base}/split-01/{base}/split-02/{base}/split-01/{base}" in keys
