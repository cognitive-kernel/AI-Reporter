import base64
import hashlib
import json
import sqlite3
import zlib
from datetime import datetime, timezone
from pathlib import Path


class KnowledgeStore:
    """Persists database metadata and reusable analysis results locally."""

    # Semantic indexes for very large catalogs can exceed SQLite's per-value
    # length limit. Keep the cache optional and bounded; analysis must continue
    # even when an index is too large to persist.
    MAX_CACHED_ANALYSIS_BYTES = 64 * 1024 * 1024
    PAYLOAD_COMPRESSION_PREFIX = "zlib-json-v1:"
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
            db.execute(
                "CREATE TABLE IF NOT EXISTS business_formulas ("
                "id INTEGER PRIMARY KEY, database_key TEXT NOT NULL, "
                "schema_fingerprint TEXT NOT NULL, schema_name TEXT NOT NULL, "
                "table_name TEXT NOT NULL, formula_name TEXT NOT NULL, "
                "expression TEXT NOT NULL, referenced_columns TEXT NOT NULL, "
                "version INTEGER NOT NULL, status TEXT NOT NULL, "
                "confirmed_by TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', "
                "created_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_business_formulas_lookup "
                "ON business_formulas(database_key, schema_name, table_name, formula_name, id)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS business_rule_candidates ("
                "id INTEGER PRIMARY KEY, database_key TEXT NOT NULL, "
                "schema_fingerprint TEXT NOT NULL, schema_name TEXT NOT NULL, "
                "table_name TEXT NOT NULL, candidate_name TEXT NOT NULL, "
                "definition TEXT NOT NULL, evidence TEXT NOT NULL, "
                "version INTEGER NOT NULL, status TEXT NOT NULL, "
                "proposed_by TEXT NOT NULL, approved_by TEXT NOT NULL DEFAULT '', "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_business_rule_candidates_lookup "
                "ON business_rule_candidates(database_key, schema_fingerprint, status, id)"
            )


    def _connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False, default=str)

    @classmethod
    def _encode_payload(cls, value):
        """Serialize a durable payload, compressing it when that reduces storage."""
        serialized = cls._json(value)
        raw = serialized.encode("utf-8")
        compressed = zlib.compress(raw, level=6)
        encoded = cls.PAYLOAD_COMPRESSION_PREFIX + base64.b64encode(compressed).decode("ascii")
        return encoded if len(encoded) < len(serialized) else serialized

    @classmethod
    def _decode_payload(cls, payload):
        """Read both compressed payloads and legacy plain-JSON rows."""
        if isinstance(payload, str) and payload.startswith(cls.PAYLOAD_COMPRESSION_PREFIX):
            encoded = payload[len(cls.PAYLOAD_COMPRESSION_PREFIX):]
            raw = zlib.decompress(base64.b64decode(encoded, validate=True))
            return json.loads(raw.decode("utf-8"))
        return json.loads(payload)

    def save_snapshot(self, snapshot):
        payload = self._encode_payload(snapshot)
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
        return {"id": int(row[0]), "snapshot": self._decode_payload(row[1])}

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
            snapshot = self._decode_payload(row[2])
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
        return {"id": int(row[0]), "created_at": row[1], "snapshot": self._decode_payload(row[2])}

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
        return self._decode_payload(row[0]) if row else None

    def get_latest_cached_analysis(self, snapshot_id, cache_type):
        """Read the newest cached payload for a type regardless of its old version key."""
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM analysis_cache "
                "WHERE snapshot_id=? AND cache_type=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (snapshot_id, cache_type),
            ).fetchone()
        return self._decode_payload(row[0]) if row else None

    def save_cached_analysis(self, snapshot_id, cache_type, key, payload):
        digest = self._cache_key(key)
        serialized = self._json(payload)
        # Only the optional semantic map may be skipped. Table profiles are
        # required by profile endpoints and must remain available after scans.
        if (
            cache_type == "semantic_map"
            and len(serialized.encode("utf-8")) > self.MAX_CACHED_ANALYSIS_BYTES
        ):
            return False
        with self._connect() as db:
            db.execute(
                "INSERT INTO analysis_cache(snapshot_id,cache_type,cache_key,payload,created_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(snapshot_id,cache_type,cache_key) "
                "DO UPDATE SET payload=excluded.payload, created_at=excluded.created_at",
                (snapshot_id, cache_type, digest, self._encode_payload(payload),
                 datetime.now(timezone.utc).isoformat()),
            )
        return True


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


    def save_business_formula(
        self, source, schema_fingerprint, schema_name, table_name, formula_name,
        expression, referenced_columns, note="", confirmed_by="user",
    ):
        """Persist a user-confirmed formula against the exact catalog fingerprint."""
        database_key = self._database_key(source)
        fields = {
            "schema_fingerprint": (schema_fingerprint, 64),
            "schema_name": (schema_name, 128),
            "table_name": (table_name, 128),
            "formula_name": (formula_name, 128),
            "expression": (expression, 1000),
        }
        for name, (value, limit) in fields.items():
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"Invalid {name}")
        if not isinstance(referenced_columns, (list, tuple)) or not referenced_columns:
            raise ValueError("Formula must reference at least one catalog column")
        columns = sorted({str(item).strip() for item in referenced_columns if str(item).strip()})
        if not columns or len(columns) > 64 or any(len(item) > 128 for item in columns):
            raise ValueError("Invalid formula column list")
        note = str(note or "").strip()
        if len(note) > 2000:
            raise ValueError("Formula note must not exceed 2000 characters")
        confirmed_by = str(confirmed_by or "user").strip()[:128]
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(MAX(version),0) FROM business_formulas "
                "WHERE database_key=? AND schema_name=? AND table_name=? AND formula_name=?",
                (database_key, schema_name, table_name, formula_name),
            ).fetchone()
            version = int(row[0] or 0) + 1
            cursor = db.execute(
                "INSERT INTO business_formulas(database_key,schema_fingerprint,schema_name,"
                "table_name,formula_name,expression,referenced_columns,version,status,"
                "confirmed_by,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (database_key, schema_fingerprint, schema_name, table_name, formula_name,
                 expression, self._json(columns), version, "user_confirmed",
                 confirmed_by, note, created_at),
            )
            return int(cursor.lastrowid)

    def get_business_formulas(self, source, schema_fingerprint, limit=100):
        """Return only formulas confirmed for the current exact catalog fingerprint."""
        database_key = self._database_key(source)
        with self._connect() as db:
            rows = db.execute(
                "SELECT f.id,f.schema_name,f.table_name,f.formula_name,f.expression,"
                "f.referenced_columns,f.version,f.confirmed_by,f.note,f.created_at "
                "FROM business_formulas f WHERE f.database_key=? "
                "AND f.schema_fingerprint=? AND f.status='user_confirmed' "
                "AND f.id=(SELECT MAX(latest.id) FROM business_formulas latest "
                "WHERE latest.database_key=f.database_key "
                "AND latest.schema_name=f.schema_name AND latest.table_name=f.table_name "
                "AND latest.formula_name=f.formula_name) "
                "ORDER BY f.id DESC LIMIT ?",
                (database_key, schema_fingerprint, max(1, min(int(limit), 200))),
            ).fetchall()
        return [{
            "id": int(row[0]), "schema_name": row[1], "table_name": row[2],
            "formula_name": row[3], "expression": row[4],
            "referenced_columns": json.loads(row[5]), "version": int(row[6]),
            "confirmed_by": row[7], "note": row[8], "created_at": row[9],
            "status": "user_confirmed",
        } for row in rows]


    def save_business_rule_candidate(
        self, source, schema_fingerprint, definition, evidence=None,
        candidate_name="business_rule", proposed_by="automated_analysis",
    ):
        """Persist a non-executable rule hypothesis pending explicit user approval."""
        database_key = self._database_key(source)
        if not isinstance(schema_fingerprint, str) or len(schema_fingerprint) != 64:
            raise ValueError("Invalid schema_fingerprint")
        if not isinstance(definition, dict):
            raise ValueError("Business rule definition must be an object")
        candidate_name = str(candidate_name or "").strip()
        if not candidate_name or len(candidate_name) > 128:
            raise ValueError("Invalid candidate_name")
        evidence = evidence if isinstance(evidence, (dict, list)) else {}
        definition_json = self._json(definition)
        evidence_json = self._json(evidence)
        if len(definition_json) > 50000 or len(evidence_json) > 50000:
            raise ValueError("Business rule candidate payload is too large")
        scope = definition.get("scope") or {}
        schema_name = str(scope.get("schema") or "").strip()
        table_name = str(scope.get("table") or "").strip()
        if not schema_name or len(schema_name) > 128 or not table_name or len(table_name) > 128:
            raise ValueError("Business rule candidate scope is invalid")
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            existing = db.execute(
                "SELECT id FROM business_rule_candidates WHERE database_key=? "
                "AND schema_fingerprint=? AND schema_name=? AND table_name=? "
                "AND candidate_name=? AND definition=? AND status IN ('candidate','approved') "
                "ORDER BY id DESC LIMIT 1",
                (database_key, schema_fingerprint, schema_name, table_name,
                 candidate_name, definition_json),
            ).fetchone()
            if existing:
                return int(existing[0])
            row = db.execute(
                "SELECT COALESCE(MAX(version),0) FROM business_rule_candidates "
                "WHERE database_key=? AND schema_name=? AND table_name=? AND candidate_name=?",
                (database_key, schema_name, table_name, candidate_name),
            ).fetchone()
            version = int(row[0] or 0) + 1
            cursor = db.execute(
                "INSERT INTO business_rule_candidates(database_key,schema_fingerprint,"
                "schema_name,table_name,candidate_name,definition,evidence,version,status,"
                "proposed_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (database_key, schema_fingerprint, schema_name, table_name, candidate_name,
                 definition_json, evidence_json, version, "candidate",
                 str(proposed_by or "automated_analysis")[:128], created_at, created_at),
            )
            return int(cursor.lastrowid)

    def get_business_rule_candidates(
        self, source, schema_fingerprint=None, statuses=("candidate", "approved"), limit=100,
    ):
        """Return database-scoped rule hypotheses, optionally bound to current schema."""
        database_key = self._database_key(source)
        allowed_statuses = tuple(
            status for status in statuses if status in {"candidate", "approved", "stale", "rejected"}
        )
        if not allowed_statuses:
            return []
        placeholders = ",".join("?" for _ in allowed_statuses)
        query = (
            "SELECT f.id,f.schema_fingerprint,f.schema_name,f.table_name,f.candidate_name,f.definition,"
            "f.evidence,f.version,f.status,f.proposed_by,f.approved_by,f.created_at,f.updated_at "
            f"FROM business_rule_candidates f WHERE f.database_key=? AND f.status IN ({placeholders}) "
            "AND f.id=(SELECT MAX(latest.id) FROM business_rule_candidates latest "
            "WHERE latest.database_key=f.database_key AND latest.schema_name=f.schema_name "
            "AND latest.table_name=f.table_name AND latest.candidate_name=f.candidate_name)"
        )
        params = [database_key, *allowed_statuses]
        if schema_fingerprint is not None:
            query += " AND f.schema_fingerprint=?"
            params.append(schema_fingerprint)
        query += " ORDER BY f.id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [{
            "id": int(row[0]), "schema_fingerprint": row[1],
            "schema_name": row[2], "table_name": row[3], "candidate_name": row[4],
            "definition": json.loads(row[5]), "evidence": json.loads(row[6]),
            "version": int(row[7]), "status": row[8], "proposed_by": row[9],
            "approved_by": row[10], "created_at": row[11], "updated_at": row[12],
        } for row in rows]

    def set_business_rule_candidate_status(
        self, source, candidate_id, schema_fingerprint, status, actor="user",
    ):
        """Change candidate state only when its database and catalog fingerprint still match."""
        if status not in {"approved", "rejected", "stale"}:
            raise ValueError("Unsupported business rule candidate status")
        database_key = self._database_key(source)
        updated_at = datetime.now(timezone.utc).isoformat()
        approved_by = str(actor or "user")[:128] if status == "approved" else ""
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE business_rule_candidates SET status=?,approved_by=?,updated_at=? "
                "WHERE id=? AND database_key=? AND schema_fingerprint=? AND status='candidate'",
                (status, approved_by, updated_at, int(candidate_id), database_key,
                 schema_fingerprint),
            )
            return cursor.rowcount == 1


    def mark_stale_business_rule_candidates(self, source, current_schema_fingerprint):
        """Invalidate pending hypotheses when the database catalog fingerprint changes."""
        database_key = self._database_key(source)
        updated_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE business_rule_candidates SET status='stale',updated_at=? "
                "WHERE database_key=? AND schema_fingerprint<>? AND status IN ('candidate','approved')",
                (updated_at, database_key, current_schema_fingerprint),
            )
            return cursor.rowcount


    def save_database_index(
        self, source, snapshot_id, profile, semantic_map, catalog_fingerprint,
        profile_version, semantic_map_version,
    ):
        """Atomically publish the durable, database-scoped knowledge index.

        The active index is independent of snapshot IDs. Historical snapshots
        remain available, while the latest complete index is reused on startup.
        """
        database_key = self._database_key(source)
        payload = self._encode_payload({
            "snapshot_id": int(snapshot_id),
            "profile": profile,
            "semantic_map": semantic_map,
            "catalog_fingerprint": str(catalog_fingerprint or ""),
            "profile_version": str(profile_version or ""),
            "semantic_map_version": str(semantic_map_version or ""),
        })
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS database_indexes ("
                "database_key TEXT PRIMARY KEY, source_identity TEXT NOT NULL, "
                "snapshot_id INTEGER NOT NULL, catalog_fingerprint TEXT NOT NULL, "
                "profile_version TEXT NOT NULL, semantic_map_version TEXT NOT NULL, "
                "payload TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO database_indexes(database_key,source_identity,snapshot_id,"
                "catalog_fingerprint,profile_version,semantic_map_version,payload,generation,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,1,?,?) "
                "ON CONFLICT(database_key) DO UPDATE SET "
                "source_identity=excluded.source_identity,snapshot_id=excluded.snapshot_id,"
                "catalog_fingerprint=excluded.catalog_fingerprint,"
                "profile_version=excluded.profile_version,"
                "semantic_map_version=excluded.semantic_map_version,payload=excluded.payload,"
                "generation=database_indexes.generation+1,updated_at=excluded.updated_at",
                (database_key, self._json({
                    "host": str(source.get("host") or "").strip().casefold(),
                    "port": int(source.get("port") or 1433),
                    "database": str(source.get("database") or "").strip(),
                }), int(snapshot_id), str(catalog_fingerprint or ""),
                 str(profile_version or ""), str(semantic_map_version or ""),
                 payload, now, now),
            )

    def get_database_index(self, source):
        """Return the active durable index for one exact database identity."""
        database_key = self._database_key(source)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS database_indexes ("
                "database_key TEXT PRIMARY KEY, source_identity TEXT NOT NULL, "
                "snapshot_id INTEGER NOT NULL, catalog_fingerprint TEXT NOT NULL, "
                "profile_version TEXT NOT NULL, semantic_map_version TEXT NOT NULL, "
                "payload TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            row = db.execute(
                "SELECT payload,generation,created_at,updated_at FROM database_indexes "
                "WHERE database_key=?", (database_key,)
            ).fetchone()
        if not row:
            return None
        return {
            **self._decode_payload(row[0]),
            "generation": int(row[1]),
            "created_at": row[2],
            "updated_at": row[3],
        }

    def delete_database_index(self, source):
        """Remove only the active index; historical snapshots are preserved."""
        database_key = self._database_key(source)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS database_indexes ("
                "database_key TEXT PRIMARY KEY, source_identity TEXT NOT NULL, "
                "snapshot_id INTEGER NOT NULL, catalog_fingerprint TEXT NOT NULL, "
                "profile_version TEXT NOT NULL, semantic_map_version TEXT NOT NULL, "
                "payload TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            cursor = db.execute(
                "DELETE FROM database_indexes WHERE database_key=?", (database_key,)
            )
            return cursor.rowcount == 1


    def get_analysis_checkpoint(self, source, stage, unit_key, fingerprint):
        """Load a completed unit only when its input fingerprint still matches."""
        database_key = self._database_key(source)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_checkpoints ("
                "database_key TEXT NOT NULL, stage TEXT NOT NULL, unit_key TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY(database_key,stage,unit_key))"
            )
            row = db.execute(
                "SELECT payload FROM analysis_checkpoints WHERE database_key=? "
                "AND stage=? AND unit_key=? AND fingerprint=? AND status='completed'",
                (database_key, str(stage), str(unit_key), str(fingerprint)),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def save_analysis_checkpoint(
        self, source, stage, unit_key, fingerprint, payload, status="completed",
    ):
        """Atomically persist one completed analysis unit for crash-safe resume."""
        database_key = self._database_key(source)
        serialized = self._json(payload)
        if len(serialized.encode("utf-8")) > 16 * 1024 * 1024:
            raise ValueError("Analysis checkpoint exceeds the 16 MiB safety limit")
        if status not in {"completed", "failed", "in_progress"}:
            raise ValueError("Unsupported analysis checkpoint status")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_checkpoints ("
                "database_key TEXT NOT NULL, stage TEXT NOT NULL, unit_key TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY(database_key,stage,unit_key))"
            )
            db.execute(
                "INSERT INTO analysis_checkpoints(database_key,stage,unit_key,fingerprint,"
                "payload,status,updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(database_key,stage,unit_key) DO UPDATE SET "
                "fingerprint=excluded.fingerprint,payload=excluded.payload,"
                "status=excluded.status,updated_at=excluded.updated_at",
                (database_key, str(stage), str(unit_key), str(fingerprint),
                 serialized, status, now),
            )

    def clear_analysis_checkpoints(self, source, stage=None):
        """Invalidate checkpoints for one database, optionally for one stage."""
        database_key = self._database_key(source)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_checkpoints ("
                "database_key TEXT NOT NULL, stage TEXT NOT NULL, unit_key TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY(database_key,stage,unit_key))"
            )
            if stage is None:
                cursor = db.execute(
                    "DELETE FROM analysis_checkpoints WHERE database_key=?", (database_key,)
                )
            else:
                cursor = db.execute(
                    "DELETE FROM analysis_checkpoints WHERE database_key=? AND stage=?",
                    (database_key, str(stage)),
                )
            return cursor.rowcount


    def get_incremental_sync_state(self, source):
        """Return the last atomically published SQL Server Change Tracking checkpoint."""
        database_key = self._database_key(source)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS incremental_sync_states ("
                "database_key TEXT PRIMARY KEY, current_version INTEGER NOT NULL, "
                "catalog_fingerprint TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "table_states TEXT NOT NULL)"
            )
            row = db.execute(
                "SELECT current_version,catalog_fingerprint,updated_at,table_states "
                "FROM incremental_sync_states WHERE database_key=?",
                (database_key,),
            ).fetchone()
        if not row:
            return None
        return {
            "current_version": int(row[0]),
            "catalog_fingerprint": row[1],
            "updated_at": row[2],
            "tables": json.loads(row[3]),
        }

    def save_incremental_sync_state(
        self, source, current_version, catalog_fingerprint, table_states,
    ):
        """Atomically publish a complete database/table Change Tracking checkpoint."""
        try:
            version = int(current_version)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid Change Tracking current version") from exc
        if version < 0:
            raise ValueError("Invalid Change Tracking current version")
        if not isinstance(catalog_fingerprint, str) or not catalog_fingerprint:
            raise ValueError("A catalog fingerprint is required")
        if not isinstance(table_states, list):
            raise ValueError("Table sync states must be a list")

        normalized = []
        seen = set()
        for item in table_states:
            if not isinstance(item, dict):
                raise ValueError("Invalid table sync state")
            schema = str(item.get("schema_name") or "").strip()
            table = str(item.get("table_name") or "").strip()
            try:
                object_id = int(item.get("object_id"))
                minimum = int(item.get("min_valid_version"))
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid table Change Tracking metadata") from exc
            key = (schema.casefold(), table.casefold())
            if not schema or not table or object_id <= 0 or minimum < 0 or key in seen:
                raise ValueError("Invalid or duplicate table Change Tracking identity")
            seen.add(key)
            if minimum > version:
                raise ValueError("Table minimum valid version exceeds database version")
            normalized.append({
                "schema_name": schema,
                "table_name": table,
                "object_id": object_id,
                "min_valid_version": minimum,
            })

        database_key = self._database_key(source)
        now = datetime.now(timezone.utc).isoformat()
        serialized = self._json(normalized)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS incremental_sync_states ("
                "database_key TEXT PRIMARY KEY, current_version INTEGER NOT NULL, "
                "catalog_fingerprint TEXT NOT NULL, updated_at TEXT NOT NULL, "
                "table_states TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO incremental_sync_states(database_key,current_version,"
                "catalog_fingerprint,updated_at,table_states) VALUES(?,?,?,?,?) "
                "ON CONFLICT(database_key) DO UPDATE SET "
                "current_version=excluded.current_version,"
                "catalog_fingerprint=excluded.catalog_fingerprint,"
                "updated_at=excluded.updated_at,table_states=excluded.table_states",
                (database_key, version, catalog_fingerprint, now, serialized),
            )

    def prune_analysis_checkpoints(self, source, stage, valid_unit_keys):
        """Remove checkpoints whose source units no longer exist or qualify."""
        database_key = self._database_key(source)
        keys = sorted({str(key) for key in (valid_unit_keys or []) if str(key)})
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_checkpoints ("
                "database_key TEXT NOT NULL, stage TEXT NOT NULL, unit_key TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY(database_key,stage,unit_key))"
            )
            if not keys:
                cursor = db.execute(
                    "DELETE FROM analysis_checkpoints WHERE database_key=? AND stage=?",
                    (database_key, str(stage)),
                )
            else:
                db.execute(
                    "CREATE TEMP TABLE valid_checkpoint_units (unit_key TEXT PRIMARY KEY)"
                )
                db.executemany(
                    "INSERT OR IGNORE INTO valid_checkpoint_units(unit_key) VALUES(?)",
                    ((key,) for key in keys),
                )
                cursor = db.execute(
                    "DELETE FROM analysis_checkpoints WHERE database_key=? AND stage=? "
                    "AND unit_key NOT IN (SELECT unit_key FROM valid_checkpoint_units)",
                    (database_key, str(stage)),
                )
            return cursor.rowcount

    def clear_analysis_checkpoint_units(self, source, stage, unit_keys):
        """Invalidate selected completed units after their source tables change."""
        database_key = self._database_key(source)
        keys = sorted({str(key) for key in (unit_keys or []) if str(key)})
        if not keys:
            return 0
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS analysis_checkpoints ("
                "database_key TEXT NOT NULL, stage TEXT NOT NULL, unit_key TEXT NOT NULL, "
                "fingerprint TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY(database_key,stage,unit_key))"
            )
            db.execute(
                "CREATE TEMP TABLE invalid_checkpoint_units (unit_key TEXT PRIMARY KEY)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO invalid_checkpoint_units(unit_key) VALUES(?)",
                ((key,) for key in keys),
            )
            cursor = db.execute(
                "DELETE FROM analysis_checkpoints WHERE database_key=? AND stage=? "
                "AND unit_key IN (SELECT unit_key FROM invalid_checkpoint_units)",
                (database_key, str(stage)),
            )
            return cursor.rowcount

