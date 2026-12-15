import json
import sqlite3
from pathlib import Path


class SettingsStore:
    """Persists non-secret preferences locally; passwords belong in the OS credential vault."""
    def __init__(self, path):
        self.path = Path(path).with_name("settings.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS preferences (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")

    def _connect(self):
        return sqlite3.connect(self.path)

    def load(self):
        with self._connect() as db:
            row = db.execute("SELECT payload FROM preferences WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}

    def save(self, values):
        payload = json.dumps(values, ensure_ascii=False)
        with self._connect() as db:
            db.execute("INSERT INTO preferences(id,payload) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload", (payload,))

    def clear(self):
        with self._connect() as db:
            db.execute("DELETE FROM preferences")
