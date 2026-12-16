from app.knowledge import KnowledgeStore


def test_snapshot_round_trip(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot = {"catalog": {"tables": [{"name": "Orders"}]}}
    store.save_snapshot(snapshot)
    assert store.latest_snapshot() == snapshot


def test_empty_store(tmp_path):
    assert KnowledgeStore(tmp_path / "empty.sqlite3").latest_snapshot() is None


def test_analysis_cache_round_trip_and_key_isolation(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "sales"}, "catalog": {}})
    profile = {"profiled_table_count": 12, "candidates": [{"table_id": "T00001"}]}
    store.save_cached_analysis(snapshot_id, "table_profile", "all_tables", profile)

    assert store.get_cached_analysis(snapshot_id, "table_profile", "all_tables") == profile
    assert store.get_cached_analysis(snapshot_id, "semantic_discovery", "all_tables") is None


def test_new_scan_preserves_previous_snapshot_and_its_cache(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "db", "port": 1433, "database": "sales"}
    old_id = store.save_snapshot({"source": source, "catalog": {"version": 1}})
    store.save_cached_analysis(old_id, "table_profile", "all_tables", {"version": 1})

    new_id = store.save_snapshot({"source": source, "catalog": {"version": 2}})

    assert store.latest_snapshot_record() == {
        "id": new_id, "snapshot": {"source": source, "catalog": {"version": 2}}
    }
    assert store.get_cached_analysis(old_id, "table_profile", "all_tables") == {"version": 1}
    assert store.get_snapshot_record(old_id)["snapshot"] == {
        "source": source, "catalog": {"version": 1}
    }
    assert store.get_cached_analysis(new_id, "table_profile", "all_tables") is None
    assert store.latest_snapshot() == {"source": source, "catalog": {"version": 2}}


def test_snapshots_for_different_databases_are_not_replaced(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    first = store.save_snapshot({"source": {"host": "db1"}, "catalog": {}})
    second = store.save_snapshot({"source": {"host": "db2"}, "catalog": {}})

    assert first != second
    assert store.latest_snapshot()["source"]["host"] == "db2"
