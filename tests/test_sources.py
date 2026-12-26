import sqlite3

import pytest

from app.sources import SourceRegistry


def profile(host="sql01", database="Finance", username="reader", **overrides):
    return {
        "display_name": f"{host}/{database}",
        "host": host,
        "port": 1433,
        "database": database,
        "username": username,
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
        **overrides,
    }


def test_connection_profiles_round_trip_and_persist_without_secrets(tmp_path):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    created = registry.add(profile())

    assert created["source_id"]
    assert created["host"] == "sql01"
    assert created["database"] == "Finance"
    assert created["is_active"] is False
    assert "password" not in created

    reopened = SourceRegistry(tmp_path / "another-path.sqlite3")
    assert reopened.get(created["source_id"]) == created
    assert reopened.list() == [created]

    with sqlite3.connect(registry.path) as db:
        stored = repr(db.execute(
            "SELECT * FROM connection_profiles"
        ).fetchall())
    assert "password" not in stored


def test_only_one_profile_can_be_active(tmp_path):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    first = registry.add(profile("sql01", "Finance"), activate=True)
    second = registry.add(profile("sql02", "Warehouse"))

    active = registry.set_active(second["source_id"])

    assert active["is_active"] is True
    assert registry.get_active()["source_id"] == second["source_id"]
    assert registry.get(first["source_id"])["is_active"] is False
    assert [item["source_id"] for item in registry.list()] == [
        second["source_id"], first["source_id"]
    ]


def test_delete_active_profile_clears_active_selection(tmp_path):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    created = registry.add(profile(), activate=True)

    assert registry.delete(created["source_id"]) is True
    assert registry.get(created["source_id"]) is None
    assert registry.get_active() is None
    assert registry.delete(created["source_id"]) is False


@pytest.mark.parametrize("secret_field", ["password", "credential"])
def test_registry_rejects_secret_fields(tmp_path, secret_field):
    values = profile()
    values[secret_field] = "must-not-be-persisted"

    with pytest.raises(ValueError, match="Secrets must not be stored"):
        SourceRegistry(tmp_path / "knowledge.sqlite3").add(values)


def test_registry_rejects_invalid_connection_metadata(tmp_path):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")

    with pytest.raises(ValueError, match="required"):
        registry.add(profile(host=""))

    with pytest.raises(ValueError, match="port"):
        registry.add(profile(port=70000))


def test_legacy_connection_profiles_are_restored_without_modifying_old_database(tmp_path):
    legacy_path = tmp_path / "knowledge.sqlite3"
    source_id = "legacy-source-id"
    columns = (
        "source_id, display_name, host, port, database_name, username, driver, "
        "encrypt, trust_server_certificate, is_active, created_at, updated_at"
    )
    values = (
        source_id, "Legacy SQL", "legacy-sql", 1433, "LegacyDb", "reader",
        "ODBC Driver 18 for SQL Server", 1, 0, 1,
        "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
    )
    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE connection_profiles ("
            "source_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, "
            "host TEXT NOT NULL, port INTEGER NOT NULL, database_name TEXT NOT NULL, "
            "username TEXT NOT NULL, driver TEXT NOT NULL, encrypt INTEGER NOT NULL, "
            "trust_server_certificate INTEGER NOT NULL, is_active INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        db.execute(
            f"INSERT INTO connection_profiles ({columns}) VALUES ({', '.join('?' for _ in values)})",
            values,
        )
        db.execute(
            "CREATE UNIQUE INDEX one_active_connection_profile "
            "ON connection_profiles(is_active) WHERE is_active = 1"
        )

    registry = SourceRegistry(legacy_path)

    restored = registry.get(source_id)
    assert restored["host"] == "legacy-sql"
    assert restored["database"] == "LegacyDb"
    assert restored["is_active"] is True
    assert len(registry.list()) == 1

    with sqlite3.connect(legacy_path) as db:
        assert db.execute(
            "SELECT source_id FROM connection_profiles"
        ).fetchone()[0] == source_id
