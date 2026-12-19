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
            db.execute(
                "CREATE TABLE IF NOT EXISTS semantic_memory ("
                "id INTEGER PRIMARY KEY, database_key TEXT NOT NULL, "
                "object_type TEXT NOT NULL, object_key TEXT NOT NULL, "
                "confirmed_role TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', "
                "confirmed_by TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_semantic_memory_lookup "
                "ON semantic_memory(database_key, object_type, object_key, id)"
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
        with self._connect() as db:
            # Preserve prior versions; latest_snapshot_record selects the active one.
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

    def latest_snapshot_record_for_source(self, source):
        """Return the newest snapshot for one exact SQL Server database identity."""
        if not isinstance(source, dict):
            raise ValueError("Database identity is required")
        identity = {
            "host": str(source.get("host") or "").strip().casefold(),
            "port": int(source.get("port") or 1433),
            "database": str(source.get("database") or "").strip(),
        }
        if not identity["host"] or not identity["database"]:
            raise ValueError("Database identity is incomplete")

        with self._connect() as db:
            rows = db.execute(
                "SELECT id, created_at, payload FROM snapshots ORDER BY id DESC"
            ).fetchall()
        for row in rows:
            snapshot = json.loads(row[2])
            candidate = snapshot.get("source") or {}
            candidate_identity = {
                "host": str(candidate.get("host") or "").strip().casefold(),
                "port": int(candidate.get("port") or 1433),
                "database": str(candidate.get("database") or "").strip(),
            }
            if candidate_identity == identity:
                return {
                    "id": int(row[0]),
                    "created_at": row[1],
                    "snapshot": snapshot,
                }
        return None

    def get_snapshot_record(self, snapshot_id):
        with self._connect() as db:
            row = db.execute(
                "SELECT id, created_at, payload FROM snapshots WHERE id=?",
                (snapshot_id,),
            ).fetchone()
        if not row:
            return None
        return {"id": int(row[0]), "created_at": row[1], "snapshot": json.loads(row[2])}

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


    @staticmethod
    def _database_key(source):
        if not isinstance(source, dict):
            raise ValueError("Database identity is required")
        identity = {
            "host": str(source.get("host") or "").strip().casefold(),
            "port": int(source.get("port") or 1433),
            "database": str(source.get("database") or "").strip(),
        }
        if not identity["host"] or not identity["database"]:
            raise ValueError("Database identity is incomplete")
        return hashlib.sha256(
            KnowledgeStore._json(identity).encode("utf-8")
        ).hexdigest()

    def save_semantic_correction(
        self, source, object_type, object_key, confirmed_role, note="", confirmed_by="user"
    ):
        if object_type not in {"table", "column", "relationship"}:
            raise ValueError("Unsupported semantic object type")
        object_key = str(object_key or "").strip()
        confirmed_role = str(confirmed_role or "").strip()
        if not object_key or len(object_key) > 512:
            raise ValueError("Object key must contain 1 to 512 characters")
        if not confirmed_role or len(confirmed_role) > 128:
            raise ValueError("Confirmed role must contain 1 to 128 characters")
        note = str(note or "").strip()
        if len(note) > 2000:
            raise ValueError("Correction note must not exceed 2000 characters")
        database_key = self._database_key(source)
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO semantic_memory(database_key,object_type,object_key,"
                "confirmed_role,note,confirmed_by,created_at) VALUES(?,?,?,?,?,?,?)",
                (database_key, object_type, object_key, confirmed_role, note,
                 str(confirmed_by or "user")[:128], created_at),
            )
            return int(cursor.lastrowid)

    def get_semantic_corrections(self, source, limit=100):
        database_key = self._database_key(source)
        with self._connect() as db:
            rows = db.execute(
                "SELECT m.id,m.object_type,m.object_key,m.confirmed_role,m.note,"
                "m.confirmed_by,m.created_at FROM semantic_memory m "
                "WHERE m.database_key=? AND m.id=("
                "SELECT MAX(latest.id) FROM semantic_memory latest "
                "WHERE latest.database_key=m.database_key "
                "AND latest.object_type=m.object_type AND latest.object_key=m.object_key) "
                "ORDER BY m.id DESC LIMIT ?",
                (database_key, max(1, min(int(limit), 500))),
            ).fetchall()
        return [{
            "id": int(row[0]), "object_type": row[1], "object_key": row[2],
            "confirmed_role": row[3], "note": row[4], "confirmed_by": row[5],
            "created_at": row[6], "status": "user_confirmed",
        } for row in rows]
