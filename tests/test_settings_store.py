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


def test_legacy_preferences_are_restored_without_modifying_old_database(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    expected = {"host": "legacy-sql", "database": "LegacyDb", "model": "qwen3:8b"}
    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE preferences "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO preferences(id, payload) VALUES(1, ?)",
            (json.dumps(expected),),
        )

    store = SettingsStore(legacy_path)

    assert store.load() == expected
    with sqlite3.connect(legacy_path) as db:
        assert json.loads(db.execute(
            "SELECT payload FROM preferences WHERE id=1"
        ).fetchone()[0]) == expected



def test_empty_new_preferences_placeholder_does_not_block_legacy_restore(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    expected = {"host": "legacy-sql", "database": "LegacyDb", "model": "qwen3:8b"}
    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE preferences "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO preferences(id, payload) VALUES(1, ?)",
            (json.dumps(expected),),
        )

    with sqlite3.connect(tmp_path / "settings.sqlite3") as db:
        db.execute(
            "CREATE TABLE preferences "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.execute("INSERT INTO preferences(id, payload) VALUES(1, '{}')")

    store = SettingsStore(legacy_path)

    assert store.load() == expected
    with sqlite3.connect(legacy_path) as db:
        assert json.loads(db.execute(
            "SELECT payload FROM preferences WHERE id=1"
        ).fetchone()[0]) == expected


def test_legacy_restore_never_overwrites_nonempty_current_preferences(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    old_values = {"host": "old-sql", "database": "OldDb"}
    current_values = {"host": "current-sql", "database": "CurrentDb"}
    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE preferences "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO preferences(id, payload) VALUES(1, ?)",
            (json.dumps(old_values),),
        )

    with sqlite3.connect(tmp_path / "settings.sqlite3") as db:
        db.execute(
            "CREATE TABLE preferences "
            "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO preferences(id, payload) VALUES(1, ?)",
            (json.dumps(current_values),),
        )

    assert SettingsStore(legacy_path).load() == current_values
