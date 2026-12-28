import json
import sqlite3
from pathlib import Path


class SettingsStore:
    """Persists non-secret preferences locally; passwords belong in the OS credential vault."""

    def __init__(self, path):
        legacy_path = Path(path)
        self.path = legacy_path.with_name("settings.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS preferences "
                "(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
            )
        self._restore_legacy_preferences(legacy_path)

    def _connect(self):
        return sqlite3.connect(self.path)

    def _restore_legacy_preferences(self, legacy_path):
        """Copy the pre-split preferences row without modifying the legacy database."""
        if not legacy_path.is_file() or legacy_path.resolve() == self.path.resolve():
            return
        try:
            legacy = sqlite3.connect(legacy_path)
            try:
                legacy.execute("PRAGMA query_only = ON")
                exists = legacy.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preferences'"
                ).fetchone()
                if not exists:
                    return
                row = legacy.execute(
                    "SELECT payload FROM preferences WHERE id=1"
                ).fetchone()
            finally:
                legacy.close()
        except sqlite3.Error:
            return
        if not row:
            return
        try:
            json.loads(row[0])
        except (TypeError, ValueError):
            return
        with self._connect() as db:
            current = db.execute(
                "SELECT payload FROM preferences WHERE id=1"
            ).fetchone()
            restore = current is None
            if current is not None:
                try:
                    current_values = json.loads(current[0])
                except (TypeError, ValueError):
                    return
                # A first-run empty placeholder must not block recovery of the
                # user's previous preferences from knowledge.sqlite3.
                restore = isinstance(current_values, dict) and not current_values
            if restore:
                db.execute(
                    "INSERT INTO preferences(id, payload) VALUES(1, ?) "
                    "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                    (row[0],),
                )

    def load(self):
        with self._connect() as db:
            row = db.execute("SELECT payload FROM preferences WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, values):
        payload = json.dumps(values, ensure_ascii=False)
        with self._connect() as db:
            db.execute(
                "INSERT INTO preferences(id,payload) VALUES(1,?) "
                "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                (payload,),
            )

    def clear(self):
        with self._connect() as db:
            db.execute("DELETE FROM preferences")
