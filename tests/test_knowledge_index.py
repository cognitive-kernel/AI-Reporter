from app.knowledge.store import KnowledgeStore


def test_database_index_is_persistent_and_scoped_to_database_identity(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "SQL01", "port": 1433, "database": "Warehouse"}
    other_source = {"host": "SQL02", "port": 1433, "database": "Warehouse"}
    profile = {"method": "profile-v1", "tables": [{"table_id": "T00001"}]}
    semantic_map = {
        "method": "semantic-v1",
        "business_concept_evidence": {
            "hypotheses": [{"concept": "unfamiliar record family"}],
            "independent_validation": {"status": "completed"},
        },
    }

    store.save_snapshot({"source": source, "catalog": {"objects": []}})
    store.save_database_index(
        source, 1, profile, semantic_map, "catalog-fingerprint",
        "profile-v1", "semantic-v1",
    )

    first = store.get_database_index(source)
    assert first["snapshot_id"] == 1
    assert first["profile"] == profile
    assert first["semantic_map"] == semantic_map
    assert first["catalog_fingerprint"] == "catalog-fingerprint"
    assert first["generation"] == 1
    assert store.get_database_index(other_source) is None

    updated_map = {**semantic_map, "method": "semantic-v2"}
    store.save_database_index(
        source, 2, profile, updated_map, "new-fingerprint",
        "profile-v1", "semantic-v2",
    )
    second = store.get_database_index(source)
    assert second["snapshot_id"] == 2
    assert second["semantic_map"]["method"] == "semantic-v2"
    assert second["generation"] == 2
    assert second["created_at"] == first["created_at"]
    assert second["updated_at"] >= first["updated_at"]


def test_database_index_can_be_explicitly_invalidated_without_deleting_snapshots(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    snapshot_id = store.save_snapshot({"source": source, "catalog": {}})
    store.save_database_index(
        source, snapshot_id, {"tables": []}, {"business_concept_evidence": {}},
        "fingerprint", "profile-v1", "semantic-v1",
    )

    assert store.delete_database_index(source) is True
    assert store.get_database_index(source) is None
    assert store.get_snapshot_record(snapshot_id)["snapshot"]["source"] == source
    assert store.delete_database_index(source) is False


def test_analysis_checkpoints_are_persistent_scoped_and_fingerprint_aware(tmp_path):
    path = tmp_path / "knowledge.sqlite3"
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    other = {"host": "sql02", "port": 1433, "database": "Warehouse"}
    store = KnowledgeStore(path)
    store.save_analysis_checkpoint(
        source, "concept_inference_batch", "batch-000001", "fingerprint-a",
        [{"concept": "observed record family"}],
    )

    reopened = KnowledgeStore(path)
    assert reopened.get_analysis_checkpoint(
        source, "concept_inference_batch", "batch-000001", "fingerprint-a"
    ) == [{"concept": "observed record family"}]
    assert reopened.get_analysis_checkpoint(
        source, "concept_inference_batch", "batch-000001", "fingerprint-b"
    ) is None
    assert reopened.get_analysis_checkpoint(
        other, "concept_inference_batch", "batch-000001", "fingerprint-a"
    ) is None
    assert reopened.clear_analysis_checkpoints(source, "concept_inference_batch") == 1
    assert reopened.get_analysis_checkpoint(
        source, "concept_inference_batch", "batch-000001", "fingerprint-a"
    ) is None



def test_large_database_index_is_compressed_without_losing_profile_or_semantics(tmp_path):
    import sqlite3

    path = tmp_path / "knowledge.sqlite3"
    store = KnowledgeStore(path)
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    profile = {
        "tables": [
            {
                "table_id": f"T{index:05d}",
                "schema": "dbo",
                "table": f"Table{index}",
                "columns": [
                    {"column": f"Column{column}", "semantic_roles": ["identifier", "dimension"]}
                    for column in range(25)
                ],
            }
            for index in range(500)
        ]
    }
    semantic_map = {
        "business_concept_evidence": {
            "hypotheses": [
                {"concept": f"candidate_{index}", "evidence": "structural evidence " * 20}
                for index in range(500)
            ]
        }
    }
    snapshot_id = store.save_snapshot({"source": source, "catalog": {"objects": []}})

    store.save_database_index(
        source, snapshot_id, profile, semantic_map, "fingerprint",
        "profile-v1", "semantic-v1",
    )

    with sqlite3.connect(path) as db:
        raw = db.execute(
            "SELECT payload FROM database_indexes WHERE snapshot_id=?", (snapshot_id,)
        ).fetchone()[0]

    assert raw.startswith(store.PAYLOAD_COMPRESSION_PREFIX)
    assert len(raw) < len(store._json({
        "snapshot_id": snapshot_id,
        "profile": profile,
        "semantic_map": semantic_map,
        "catalog_fingerprint": "fingerprint",
        "profile_version": "profile-v1",
        "semantic_map_version": "semantic-v1",
    }))
    restored = store.get_database_index(source)
    assert restored["profile"] == profile
    assert restored["semantic_map"] == semantic_map
