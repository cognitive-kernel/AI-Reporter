import json
from app.knowledge import KnowledgeStore

def test_snapshot_round_trip(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot = {"catalog": {"tables": [{"name": "Orders"}]}}
    store.save_snapshot(snapshot)
    assert store.latest_snapshot() == snapshot

def test_empty_store(tmp_path):
    assert KnowledgeStore(tmp_path / "empty.sqlite3").latest_snapshot() is None
