from app.settings_store import SettingsStore


def test_preferences_round_trip_without_secret_fields(tmp_path):
    store = SettingsStore(tmp_path / "knowledge.sqlite3")
    values = {"host": "sql01", "database": "Reporting", "model": "qwen3:8b"}
    store.save(values)
    assert store.load() == values


def test_preferences_can_be_deleted(tmp_path):
    store = SettingsStore(tmp_path / "knowledge.sqlite3")
    store.save({"model": "qwen3:8b"})
    store.clear()
    assert store.load() == {}
