"""Persistent registry for independent SQL Server connection profiles.

Connection metadata is stored locally. Passwords are deliberately excluded and
must be managed by the operating-system credential vault by the API layer.
"""
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4


_ALLOWED_FIELDS = {
    "display_name", "host", "port", "database", "username", "driver",
    "encrypt", "trust_server_certificate",
}


class SourceRegistry:
    """Stores non-secret connection profiles and one optional active source."""

    def __init__(self, path):
        self.path = Path(path).with_name("sources.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS connection_profiles (
                    source_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    database_name TEXT NOT NULL,
                    username TEXT NOT NULL,
                    driver TEXT NOT NULL,
                    encrypt INTEGER NOT NULL,
                    trust_server_certificate INTEGER NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS one_active_connection_profile "
                "ON connection_profiles(is_active) WHERE is_active = 1"
            )
        self._restore_legacy_profiles(Path(path))

    def _restore_legacy_profiles(self, legacy_path):
        """Copy pre-split connection profiles while leaving the old database intact."""
        if not legacy_path.is_file() or legacy_path.resolve() == self.path.resolve():
            return
        columns = (
            "source_id", "display_name", "host", "port", "database_name",
            "username", "driver", "encrypt", "trust_server_certificate",
            "is_active", "created_at", "updated_at",
        )
        try:
            legacy = sqlite3.connect(legacy_path)
            try:
                legacy.execute("PRAGMA query_only = ON")
                exists = legacy.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type='table' AND name='connection_profiles'"
                ).fetchone()
                if not exists:
                    return
                available = {
                    row[1] for row in legacy.execute(
                        "PRAGMA table_info(connection_profiles)"
                    ).fetchall()
                }
                if not set(columns).issubset(available):
                    return
                rows = legacy.execute(
                    "SELECT " + ", ".join(columns) + " FROM connection_profiles "
                    "ORDER BY created_at, source_id"
                ).fetchall()
            finally:
                legacy.close()
        except sqlite3.Error:
            return
        if not rows:
            return
        placeholders = ", ".join("?" for _ in columns)
        with self._connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM connection_profiles"
            ).fetchone()[0]
            if count == 0:
                db.executemany(
                    "INSERT OR IGNORE INTO connection_profiles ("
                    + ", ".join(columns) + ") VALUES (" + placeholders + ")",
                    rows,
                )

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _normalize(profile):
        if not isinstance(profile, dict):
            raise ValueError("Connection profile must be an object")
        if "password" in profile or "credential" in profile:
            raise ValueError("Secrets must not be stored in connection profiles")
        unknown = set(profile) - _ALLOWED_FIELDS
        if unknown:
            raise ValueError(f"Unsupported connection profile fields: {', '.join(sorted(unknown))}")

        host = str(profile.get("host") or "").strip()
        database = str(profile.get("database") or "").strip()
        username = str(profile.get("username") or "").strip()
        if not host or not database or not username:
            raise ValueError("host, database and username are required")

        port = int(profile.get("port", 1433))
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")

        return {
            "display_name": str(profile.get("display_name") or f"{host}/{database}").strip(),
            "host": host,
            "port": port,
            "database": database,
            "username": username,
            "driver": str(profile.get("driver") or "ODBC Driver 18 for SQL Server").strip(),
            "encrypt": bool(profile.get("encrypt", True)),
            "trust_server_certificate": bool(profile.get("trust_server_certificate", False)),
        }

    @staticmethod
    def _serialize(row):
        if row is None:
            return None
        return {
            "source_id": row["source_id"],
            "display_name": row["display_name"],
            "host": row["host"],
            "port": int(row["port"]),
            "database": row["database_name"],
            "username": row["username"],
            "driver": row["driver"],
            "encrypt": bool(row["encrypt"]),
            "trust_server_certificate": bool(row["trust_server_certificate"]),
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def add(self, profile, activate=False):
        values = self._normalize(profile)
        source_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            if activate:
                db.execute("UPDATE connection_profiles SET is_active = 0")
            db.execute(
                """
                INSERT INTO connection_profiles (
                    source_id, display_name, host, port, database_name, username,
                    driver, encrypt, trust_server_certificate, is_active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_id, values["display_name"], values["host"], values["port"],
                    values["database"], values["username"], values["driver"],
                    int(values["encrypt"]), int(values["trust_server_certificate"]),
                    int(bool(activate)), now, now,
                ),
            )
        return self.get(source_id)

    def list(self):
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM connection_profiles "
                "ORDER BY is_active DESC, display_name COLLATE NOCASE, created_at"
            ).fetchall()
        return [self._serialize(row) for row in rows]

    def get(self, source_id):
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM connection_profiles WHERE source_id = ?",
                (str(source_id),),
            ).fetchone()
        return self._serialize(row)

    def get_active(self):
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM connection_profiles WHERE is_active = 1 LIMIT 1"
            ).fetchone()
        return self._serialize(row)

    def set_active(self, source_id):
        with self._connect() as db:
            exists = db.execute(
                "SELECT 1 FROM connection_profiles WHERE source_id = ?",
                (str(source_id),),
            ).fetchone()
            if exists is None:
                raise KeyError("Connection profile was not found")
            db.execute("UPDATE connection_profiles SET is_active = 0")
            db.execute(
                "UPDATE connection_profiles SET is_active = 1, updated_at = ? "
                "WHERE source_id = ?",
                (datetime.now(timezone.utc).isoformat(), str(source_id)),
            )
        return self.get(source_id)

    def delete(self, source_id):
        with self._connect() as db:
            cursor = db.execute(
                "DELETE FROM connection_profiles WHERE source_id = ?",
                (str(source_id),),
            )
            return cursor.rowcount > 0
