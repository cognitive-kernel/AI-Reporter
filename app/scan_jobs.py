"""Durable, process-safe persistence for scan job state."""
import json
import sqlite3
import threading
import time
from pathlib import Path


class ScanJobStore:
    """SQLite-backed mapping compatible with the scan-job API."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS scan_jobs ("
                "job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_scan_jobs_updated ON scan_jobs(updated)")
            db.execute(
                "UPDATE scan_jobs SET payload=json_set(payload,'$.status','interrupted',"
                "'$.stage','interrupted','$.error',?), updated=? "
                "WHERE json_extract(payload,'$.status') IN ('queued','running')",
                ("سرور پیش از تکمیل اسکن متوقف شد؛ برای ادامه، اسکن را دوباره اجرا کنید.", time.time()),
            )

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
