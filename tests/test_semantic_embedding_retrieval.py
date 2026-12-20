from app.analysis.semantic_embedding_retrieval import (
    _safe_descriptor,
    rank_profile_tables_by_embedding,
)


class FakeStore:
    def __init__(self):
        self.cache = {}

    def get_cached_analysis(self, snapshot_id, cache_type, key):
        return self.cache.get((snapshot_id, cache_type, repr(key)))

    def save_cached_analysis(self, snapshot_id, cache_type, key, payload):
        self.cache[(snapshot_id, cache_type, repr(key))] = payload


class FakeOllama:
    def __init__(self):
        self.calls = []

    def embed(self, model, inputs):
        self.calls.append((model, inputs))
        values = [inputs] if isinstance(inputs, str) else inputs
        result = []
        for value in values:
            lowered = value.casefold()
            result.append([1.0, 0.0] if "int " in lowered or "decimal " in lowered
                          else [0.0, 1.0])
        return result


def _profile():
    return {"tables": [
        {"table_id": "T1", "schema": "dbo", "table": "Inventory",
         "semantic_tokens": ["inventory"], "sampled_rows": 8, "columns": [
             {"column": "C1", "data_type": "int", "semantic_roles": ["quantity"],
              "sample_value_semantics": {"matched_terms": {"inventory": ["stock"]}},
              "sample_values": ["SECRET-CELL-VALUE"]}]},
        {"table_id": "T2", "schema": "dbo", "table": "Customers",
         "semantic_tokens": ["customer"], "sampled_rows": 8, "columns": [
             {"column": "C2", "data_type": "nvarchar", "semantic_roles": ["name"]}]},
    ]}


def test_descriptor_excludes_object_names_semantic_labels_and_raw_values():
    descriptor = _safe_descriptor(_profile()["tables"][0])
    assert "Inventory" not in descriptor
    assert "stock" not in descriptor
    assert "SECRET-CELL-VALUE" not in descriptor
    assert "inventory" not in descriptor.casefold()
    assert "profiled_column_count" in descriptor
    assert "int" in descriptor


def test_embedding_retrieval_uses_generic_shape_and_persists_snapshot_scoped_vectors():
    store, ollama = FakeStore(), FakeOllama()
    result = rank_profile_tables_by_embedding(
        _profile(), "numeric column structure", ollama, "nomic-embed-text", store, 10,
    )
    assert [item["table_id"] for item in result] == ["T1", "T2"]
    assert result[0]["retrieval_evidence"]["raw_cell_values_embedded"] is False
    assert result[0]["retrieval_evidence"]["descriptor_version"] == "profile_embedding_v2_data_shape"
    assert len(store.cache) == 2


def test_embedding_cache_isolated_by_snapshot_and_model():
    store, ollama = FakeStore(), FakeOllama()
    profile = _profile()
    rank_profile_tables_by_embedding(profile, "numeric", ollama, "embed-a", store, 1)
    first_calls = len(ollama.calls)
    rank_profile_tables_by_embedding(profile, "numeric", ollama, "embed-a", store, 1)
    assert len(ollama.calls) == first_calls + 1
    rank_profile_tables_by_embedding(profile, "numeric", ollama, "embed-b", store, 1)
    assert len(store.cache) == 4
    rank_profile_tables_by_embedding(profile, "numeric", ollama, "embed-a", store, 2)
    assert len(store.cache) == 6


def test_embedding_retrieval_without_model_or_snapshot_falls_back_cleanly():
    store, ollama = FakeStore(), FakeOllama()
    assert rank_profile_tables_by_embedding(_profile(), "numeric", ollama, "", store, 1) == []
    assert rank_profile_tables_by_embedding(_profile(), "numeric", ollama, "embed", store, None) == []
    assert ollama.calls == []


def test_cosine_retrieval_rejects_dimension_mismatch():
    from app.analysis.semantic_embedding_retrieval import _cosine
    import pytest
    with pytest.raises(ValueError, match="dimensions"):
        _cosine([1.0, 0.0], [1.0])
