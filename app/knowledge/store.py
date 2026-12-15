import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class KnowledgeStore:
    """Persists database metadata and reusable analysis results locally."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS snapshots ("
                "id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_cache ("
                "snapshot_id INTEGER NOT NULL, cache_type TEXT NOT NULL, "
                "cache_key TEXT NOT NULL, payload TEXT NOT NULL, "
                "created_at TEXT NOT NULL, PRIMARY KEY(snapshot_id, cache_type, cache_key), "
                "FOREIGN KEY(snapshot_id) REFERENCES snapshots(id) ON DELETE CASCADE)"
            )

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False, default=str)

    def save_snapshot(self, snapshot):
        payload = self._json(snapshot)
        source = snapshot.get("source") or {}
        with self._connect() as db:
            # Keep one current catalog per SQL Server/database identity.
            if source:
                rows = db.execute(
                    "SELECT id, payload FROM snapshots ORDER BY id DESC"
                ).fetchall()
                for old_id, old_payload in rows:
                    try:
                        old_source = json.loads(old_payload).get("source") or {}
                    except (TypeError, ValueError):
                        continue
                    if old_source == source:
                        db.execute("DELETE FROM snapshots WHERE id = ?", (old_id,))
            cursor = db.execute(
                "INSERT INTO snapshots(created_at,payload) VALUES(?,?)",
                (datetime.now(timezone.utc).isoformat(), payload),
            )
            return int(cursor.lastrowid)

    def latest_snapshot_record(self):
        with self._connect() as db:
            row = db.execute(
                "SELECT id, payload FROM snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return {"id": int(row[0]), "snapshot": json.loads(row[1])}

    def latest_snapshot(self):
        record = self.latest_snapshot_record()
        return record["snapshot"] if record else None

    @staticmethod
    def _cache_key(value):
        if isinstance(value, str):
            raw = value.strip().casefold()
        else:
            raw = KnowledgeStore._json(value)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_cached_analysis(self, snapshot_id, cache_type, key):
        digest = self._cache_key(key)
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM analysis_cache "
                "WHERE snapshot_id=? AND cache_type=? AND cache_key=?",
                (snapshot_id, cache_type, digest),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def save_cached_analysis(self, snapshot_id, cache_type, key, payload):
        digest = self._cache_key(key)
        with self._connect() as db:
            db.execute(
                "INSERT INTO analysis_cache(snapshot_id,cache_type,cache_key,payload,created_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(snapshot_id,cache_type,cache_key) "
                "DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at",
                (snapshot_id, cache_type, digest, self._json(payload),
                 datetime.now(timezone.utc).isoformat()),
            )
