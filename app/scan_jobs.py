"""Durable, process-safe persistence for scan job state."""
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class ScanJobStore:
    """SQLite-backed mapping compatible with the scan-job API."""

    def __init__(self, path, legacy_path=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            existing = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_jobs'"
            ).fetchone()
            if existing:
                columns = {
                    row[1] for row in db.execute("PRAGMA table_info(scan_jobs)").fetchall()
                }
                expected = {"job_id", "payload", "updated"}
                if not expected.issubset(columns):
                    modern = {
                        "job_id", "source_key", "status", "payload_json",
                        "created_at", "updated_at",
                    }
                    if not modern.issubset(columns):
                        raise RuntimeError(
                            "Unsupported scan_jobs database schema; original table was left untouched."
                        )
                    archive = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='scan_jobs_schema_v2_archive'"
                    ).fetchone()
                    if archive:
                        raise RuntimeError(
                            "Both an incompatible scan_jobs table and its migration archive exist; "
                            "manual inspection is required to avoid overwriting scan history."
                        )
                    # Keep the original table intact as an archive. The conversion below
                    # copies every serialized job payload into the schema used by this release.
                    db.execute(
                        "ALTER TABLE scan_jobs RENAME TO scan_jobs_schema_v2_archive"
                    )
            db.execute(
                "CREATE TABLE IF NOT EXISTS scan_jobs ("
                "job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
            )
            archived = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='scan_jobs_schema_v2_archive'"
            ).fetchone()
            if archived:
                db.execute(
                    "INSERT OR IGNORE INTO scan_jobs(job_id, payload, updated) "
                    "SELECT job_id, payload_json, updated_at "
                    "FROM scan_jobs_schema_v2_archive"
                )
            db.execute("CREATE INDEX IF NOT EXISTS idx_scan_jobs_updated ON scan_jobs(updated)")
        if legacy_path is not None:
            self._copy_legacy_jobs(Path(legacy_path))
        with self._connect() as db:
            db.execute(
                "UPDATE scan_jobs SET payload=json_set(payload,'$.status','interrupted',"
                "'$.stage','interrupted','$.error',?), updated=? "
                "WHERE json_extract(payload,'$.status') IN ('queued','running')",
                ("سرور پیش از تکمیل اسکن متوقف شد؛ برای ادامه، اسکن را دوباره اجرا کنید.", time.time()),
            )

    def _copy_legacy_jobs(self, legacy_path):
        """Copy compatible legacy jobs; leave the original database and rows untouched."""
        try:
            source = legacy_path.expanduser().resolve()
            target = self.path.expanduser().resolve()
            if source == target or not source.is_file():
                return
            uri = source.as_uri() + "?mode=ro"
            with sqlite3.connect(uri, uri=True, timeout=10) as legacy:
                table = legacy.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_jobs'"
                ).fetchone()
                if table is None:
                    return
                columns = {
                    row[1] for row in legacy.execute("PRAGMA table_info(scan_jobs)").fetchall()
                }
                legacy_columns = {"job_id", "payload", "updated"}
                modern_columns = {
                    "job_id", "source_key", "status", "payload_json",
                    "created_at", "updated_at",
                }
                if legacy_columns.issubset(columns):
                    rows = legacy.execute(
                        "SELECT job_id, payload, updated FROM scan_jobs"
                    ).fetchall()
                elif modern_columns.issubset(columns):
                    # Older releases stored the complete job document in payload_json
                    # and kept indexed status/source metadata in separate columns.
                    # Import only the serialized payload; the legacy DB stays read-only.
                    rows = legacy.execute(
                        "SELECT job_id, payload_json, updated_at FROM scan_jobs"
                    ).fetchall()
                else:
                    logger.warning(
                        "Legacy scan history has an unsupported schema "
                        "(columns=%s); source data was left untouched",
                        ",".join(sorted(columns)),
                    )
                    return
            valid_rows = []
            for job_id, payload, updated in rows:
                try:
                    json.loads(payload)
                except (TypeError, ValueError):
                    logger.warning("Skipped one malformed legacy scan record; source data was left untouched")
                    continue
                valid_rows.append((job_id, payload, updated))
            if valid_rows:
                with self._connect() as db:
                    db.executemany(
                        "INSERT OR IGNORE INTO scan_jobs(job_id,payload,updated) VALUES(?,?,?)",
                        valid_rows,
                    )
                logger.info("Copied %s legacy scan record(s) into the dedicated scan store", len(valid_rows))
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Legacy scan history could not be copied (%s); source data was left untouched",
                           type(exc).__name__)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    @staticmethod
    def _decode(payload):
        return json.loads(payload)

    def __getitem__(self, job_id):
        with self._lock, self._connect() as db:
            row = db.execute("SELECT payload FROM scan_jobs WHERE job_id=?", (str(job_id),)).fetchone()
        if row is None:
            raise KeyError(job_id)
        return self._decode(row[0])

    def __setitem__(self, job_id, value):
        payload = json.dumps(value, ensure_ascii=False, default=str)
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO scan_jobs(job_id,payload,updated) VALUES(?,?,?) "
                "ON CONFLICT(job_id) DO UPDATE SET payload=excluded.payload,updated=excluded.updated",
                (str(job_id), payload, time.time()),
            )

    def get(self, job_id, default=None):
        try:
            return self[job_id]
        except KeyError:
            return default

    def __contains__(self, job_id):
        with self._lock, self._connect() as db:
            return db.execute("SELECT 1 FROM scan_jobs WHERE job_id=?", (str(job_id),)).fetchone() is not None

    def items(self):
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT job_id,payload FROM scan_jobs ORDER BY updated DESC").fetchall()
        return [(job_id, self._decode(payload)) for job_id, payload in rows]

    def pop(self, job_id, default=None):
        with self._lock, self._connect() as db:
            row = db.execute("SELECT payload FROM scan_jobs WHERE job_id=?", (str(job_id),)).fetchone()
            if row is None:
                return default
            db.execute("DELETE FROM scan_jobs WHERE job_id=?", (str(job_id),))
        return self._decode(row[0])

    def save(self, job_id, value):
        self[job_id] = value

    def prune(self, keep=100):
        with self._lock, self._connect() as db:
            db.execute(
                "DELETE FROM scan_jobs WHERE job_id IN "
                "(SELECT job_id FROM scan_jobs ORDER BY updated DESC LIMIT -1 OFFSET ?)",
                (max(1, int(keep)),),
            )
