from app.settings_store import SettingsStore
from app.sources import SourceRegistry


def test_legacy_connection_preferences_are_restored_once(monkeypatch, tmp_path):
    import app.main as main

    preferences = SettingsStore(tmp_path / "knowledge.sqlite3")
    preferences.save({
        "host": "sql01",
        "port": 1433,
        "database": "Reporting",
        "username": "reader",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    })
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")

    class FakeCredentials:
        def __init__(self):
            self.values = {}

        def get(self, source_id):
            return self.values.get(source_id)

        def set(self, source_id, password):
            self.values[source_id] = password

    credentials = FakeCredentials()
    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main, "sources", registry)
    monkeypatch.setattr(main, "source_credentials", credentials)
    monkeypatch.setattr(main, "_password", lambda: "legacy-secret")

    main._restore_legacy_source_profile()
    main._restore_legacy_source_profile()

    profiles = registry.list()
    assert len(profiles) == 1
    assert profiles[0]["host"] == "sql01"
    assert profiles[0]["database"] == "Reporting"
    assert profiles[0]["is_active"] is True
    assert credentials.values[profiles[0]["source_id"]] == "legacy-secret"


def test_legacy_connection_restore_skips_incomplete_preferences(monkeypatch, tmp_path):
    import app.main as main

    preferences = SettingsStore(tmp_path / "knowledge.sqlite3")
    preferences.save({"host": "sql01", "database": "Reporting"})
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main, "sources", registry)

    main._restore_legacy_source_profile()

    assert registry.list() == []
