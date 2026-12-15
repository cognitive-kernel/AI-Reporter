import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class KnowledgeStore:
    """Stores metadata snapshots only; credentials and row data are excluded."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS snapshots (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL)")

    def _connect(self):
        return sqlite3.connect(self.path)

    def save_snapshot(self, snapshot):
        payload = json.dumps(snapshot, ensure_ascii=False, default=str)
        with self._connect() as db:
            cursor = db.execute("INSERT INTO snapshots(created_at,payload) VALUES(?,?)",
                (datetime.now(timezone.utc).isoformat(), payload))
            return int(cursor.lastrowid)

    def latest_snapshot(self):
        with self._connect() as db:
            row = db.execute("SELECT payload FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None
