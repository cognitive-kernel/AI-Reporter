from types import SimpleNamespace

from app.routes.sources import list_sources
from app.settings_store import SettingsStore
from app.sources import SourceRegistry


class FakeCredentials:
    def __init__(self, password=None):
        self.password = password
        self.values = {}

    def get(self, key):
        if key == "SQLServer":
            return self.password
        return self.values.get(key)

    def set(self, key, password):
        self.values[key] = password

    def delete(self, key):
        return self.values.pop(key, None) is not None


def test_legacy_default_connection_is_restored_to_source_registry(tmp_path):
    preferences = SettingsStore(tmp_path / "knowledge.sqlite3")
    preferences.save({
        "host": "legacy-sql",
        "port": 1433,
        "database": "Reporting",
        "username": "reader",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    })
    sources = SourceRegistry(tmp_path / "knowledge.sqlite3")
    legacy_credentials = FakeCredentials("legacy-password")
    source_credentials = FakeCredentials()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        preferences=preferences,
        sources=sources,
        default_credentials=legacy_credentials,
        source_credentials=source_credentials,
    )))

    response = list_sources(request)

    assert len(response["sources"]) == 1
    restored = response["sources"][0]
    assert restored["host"] == "legacy-sql"
    assert restored["database"] == "Reporting"
    assert restored["is_active"] is True
    assert source_credentials.values[restored["source_id"]] == "legacy-password"
    assert preferences.load()["host"] == "legacy-sql"


def test_legacy_source_restore_does_not_duplicate_existing_profile(tmp_path):
    preferences = SettingsStore(tmp_path / "knowledge.sqlite3")
    preferences.save({
        "host": "legacy-sql", "database": "Reporting", "username": "reader",
    })
    sources = SourceRegistry(tmp_path / "knowledge.sqlite3")
    existing = sources.add({
        "display_name": "Legacy",
        "host": "legacy-sql",
        "port": 1433,
        "database": "Reporting",
        "username": "reader",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    }, activate=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        preferences=preferences,
        sources=sources,
        default_credentials=FakeCredentials(),
        source_credentials=FakeCredentials(),
    )))

    response = list_sources(request)

    assert len(response["sources"]) == 1
    assert response["sources"][0]["source_id"] == existing["source_id"]
