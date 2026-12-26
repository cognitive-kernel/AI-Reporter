import app.main as main
from app.analysis.data_profiler import DataProfiler
from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
from app.knowledge.store import KnowledgeStore


def _snapshot(source):
    return {
        "source": source,
        "catalog": {"objects": [], "columns": [], "change_tracking": [{"current_version": 12, "tracked_table_count": 1, "user_table_count": 1}]},
        "catalog_summary": {"object_count": 0},
        "coverage": {"unavailable_count": 0, "limitations": []},
        "constraint_validation": {},
        "unavailable": [],
        "module_live_validation": {"validated_count": 0, "failed_count": 0},
    }


def _profile():
    return {
        "method": DataProfiler.VERSION,
        "indexed_table_count": 1,
        "profiled_table_count": 1,
        "failed_table_count": 0,
        "truncated": False,
        "deep_profile": {"pending_table_count": 0},
        "view_profiles": [],
        "view_identity_map": {},
        "view_profile_summary": {
            "total_view_count": 0, "profiled_view_count": 0,
            "failed_view_count": 0, "truncated": False,
        },
        "raw_values_disclosed": False,
        "tables": [],
    }


def _semantic_map():
    return {
        "method": SEMANTIC_MAP_VERSION,
        "business_concept_hypothesis_count": 2,
        "structural_hypothesis_count": 1,
        "data_shape_hypothesis_count": 0,
        "business_concept_evidence": {
            "hypotheses": [{"concept": "open vocabulary concept"}],
            "hypothesis_count": 2,
            "inference_status": "completed",
            "validation_status": "completed",
        },
    }


def test_scan_reuses_persistent_index_after_confirming_catalog_is_unchanged(monkeypatch, tmp_path):
    source = {"host": "sql01", "port": 1433, "database": "Finance"}
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot(source))
    profile, semantic_map = _profile(), _semantic_map()
    store.save_database_index(
        source, snapshot_id, profile, semantic_map,
        main._catalog_fingerprint(_snapshot(source)), DataProfiler.VERSION,
        f"{SEMANTIC_MAP_VERSION}:{DataProfiler.VERSION}",
    )
    monkeypatch.setattr(main, "store", store)

    class ReadOnlyConnection:
        def close(self):
            pass

    monkeypatch.setattr(main, "connect", lambda _credentials: ReadOnlyConnection())
    monkeypatch.setattr(main, "inspect_database", lambda _connection: _snapshot(source))
    monkeypatch.setattr(main, "validate_database_constraints", lambda *_args, **_kwargs: {})
    request = main.ConnectionRequest(
        host=source["host"], port=source["port"], database=source["database"],
        username="readonly", password="secret",
    )

    result = main.scan_database(request)

    assert result["index_reused"] is True
    assert result["snapshot_id"] == snapshot_id
    assert result["profile_summary"]["business_concept_hypothesis_count"] == 2


def test_scan_promotes_legacy_snapshot_cache_before_reuse(monkeypatch, tmp_path):
    source = {"host": "sql01", "port": 1433, "database": "Finance"}
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot(source))
    profile, semantic_map = _profile(), _semantic_map()
    store.save_cached_analysis(snapshot_id, "table_profile", DataProfiler.VERSION, profile)
    store.save_cached_analysis(
        snapshot_id, "semantic_map",
        f"{SEMANTIC_MAP_VERSION}:{profile['method']}", semantic_map,
    )
    monkeypatch.setattr(main, "store", store)

    result = main._cached_scan_response(source)

    assert result["index_reused"] is True
    assert store.get_database_index(source)["snapshot_id"] == snapshot_id


def test_scan_promotes_legacy_profile_when_profiler_version_key_changed(monkeypatch, tmp_path):
    source = {"host": "sql01", "port": 1433, "database": "Finance"}
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot(source))
    old_profile = {**_profile(), "method": "legacy-profiler-v1"}
    old_semantic_map = {**_semantic_map(), "method": "legacy-semantic-v1"}
    store.save_cached_analysis(snapshot_id, "table_profile", "legacy-profiler-v1", old_profile)
    store.save_cached_analysis(snapshot_id, "semantic_map", "legacy-semantic-v1", old_semantic_map)
    monkeypatch.setattr(main, "store", store)

    result = main._cached_scan_response(source)

    assert result is not None
    assert result["snapshot_id"] == snapshot_id
    assert result["index_reused"] is True
    assert result["profile_summary"]["profiled_table_count"] == 1
    assert store.get_database_index(source)["profile"]["method"] == "legacy-profiler-v1"


def test_scan_snapshot_load_does_not_require_legacy_semantic_map(monkeypatch, tmp_path):
    source = {"host": "sql01", "port": 1433, "database": "Finance"}
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot(_snapshot(source))
    old_profile = {**_profile(), "method": "legacy-profiler-v1"}
    store.save_cached_analysis(snapshot_id, "table_profile", "legacy-profiler-v1", old_profile)
    monkeypatch.setattr(main, "store", store)

    result = main._cached_scan_response(source)

    assert result is not None
    assert result["snapshot_id"] == snapshot_id
    assert result["profile_summary"]["profiled_table_count"] == 1
    assert store.get_database_index(source)["semantic_map"] == {}


def test_catalog_cache_reuse_requires_change_tracking_for_every_user_table():
    assert main._has_complete_change_tracking(_snapshot({"host": "sql01"})) is True

    incomplete = _snapshot({"host": "sql01"})
    incomplete["catalog"]["change_tracking"][0]["tracked_table_count"] = 0
    assert main._has_complete_change_tracking(incomplete) is False

    disabled = _snapshot({"host": "sql01"})
    disabled["catalog"]["change_tracking"][0]["current_version"] = None
    assert main._has_complete_change_tracking(disabled) is False


def test_deep_profile_queue_must_be_complete_before_index_reuse():
    assert main._deep_profile_queue_complete({
        "deep_profile": {"pending_table_count": 0},
        "view_profile_summary": {
            "total_view_count": 0, "profiled_view_count": 0,
            "failed_view_count": 0, "truncated": False,
        },
    }) is True
    assert main._deep_profile_queue_complete({
        "deep_profile": {"pending_table_count": 0},
        "view_profile_summary": {
            "total_view_count": 2, "profiled_view_count": 1,
            "failed_view_count": 1, "truncated": True,
        },
    }) is False
    assert main._deep_profile_queue_complete({
        "deep_profile": {"pending_table_count": 3}
    }) is False
    assert main._deep_profile_queue_complete({}) is False
    assert main._deep_profile_queue_complete({
        "deep_profile": {"pending_table_count": "unknown"}
    }) is False


def test_index_cache_requires_current_semantic_map_version():
    from app.analysis.semantic_map import VERSION

    profile_version = "database_wide_profile_v18_view_aware_resumable_deep_queue"
    current = {
        "profile": {"method": profile_version},
        "semantic_map_version": f"{VERSION}:{profile_version}",
    }
    outdated = {
        "profile": {"method": profile_version},
        "semantic_map_version": f"semantic_map_v10_stable_inference_batches:{profile_version}",
    }

    assert main._semantic_map_version_current(current) is True
    assert main._semantic_map_version_current(outdated) is False
    assert main._semantic_map_version_current({}) is False
