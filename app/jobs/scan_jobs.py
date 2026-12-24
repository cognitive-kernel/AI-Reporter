"""Durable scan-job state for local and service deployments."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class ScanJobStore:
    ACTIVE = {"queued", "running"}

    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS scan_jobs (
                    job_id TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )"""
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_scan_jobs_source_status "
                "ON scan_jobs(source_key, status)"
            )

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=15000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _encode(job: dict[str, Any]) -> str:
        return json.dumps(job, ensure_ascii=False, default=str, separators=(",", ":"))

    def create(self, job: dict[str, Any], source_key: str) -> None:
        now = time.time()
        payload = dict(job, source_key=source_key, created_at=now, updated_at=now)
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO scan_jobs(job_id, source_key, status, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (payload["job_id"], source_key, payload["status"], self._encode(payload), now, now),
            )

    def create_if_no_active(self, job: dict[str, Any], source_key: str) -> dict[str, Any] | None:
        now = time.time()
        payload = dict(job, source_key=source_key, created_at=now, updated_at=now)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT job_id, payload_json, status, updated_at FROM scan_jobs WHERE source_key=? "
                "AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",
                (source_key,),
            ).fetchone()
            if row and (
                row["status"] == "queued" or row["updated_at"] >= now - 300
            ):
                return json.loads(row["payload_json"])
            if row:
                stale = json.loads(row["payload_json"])
                stale.update({
                    "status": "failed", "stage": "interrupted",
                    "error": "فرآیند اجرای اسکن متوقف شده است؛ اسکن دوباره آغاز می‌شود.",
                    "error_type": "InterruptedScanJob", "updated_at": now,
                })
                connection.execute(
                    "UPDATE scan_jobs SET status='failed', payload_json=?, updated_at=? WHERE job_id=?",
                    (self._encode(stale), now, row["job_id"]),
                )
            connection.execute(
                "INSERT INTO scan_jobs(job_id, source_key, status, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (payload["job_id"], source_key, payload["status"], self._encode(payload), now, now),
            )
        return None

    def enqueue(self, job: dict[str, Any], source_key: str) -> dict[str, Any]:
        """Persist a serializable task; return an existing active job when one exists."""
        active = self.create_if_no_active(job, source_key)
        if active is not None:
            return active
        return self.get(job["job_id"]) or dict(job, source_key=source_key)

    def claim_next(self, worker_pid: int) -> dict[str, Any] | None:
        """Atomically lease the oldest queued task to exactly one worker."""
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT job_id, payload_json FROM scan_jobs WHERE status='queued' "
                "ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            payload = json.loads(row["payload_json"])
            payload.update({
                "status": "running",
                "stage": payload.get("stage") if payload.get("stage") not in {"queued", "interrupted"} else "resuming",
                "worker_pid": int(worker_pid),
                "attempt": int(payload.get("attempt") or 0) + 1,
                "worker_started_at": now,
                "updated": now,
                "updated_at": now,
            })
            connection.execute(
                "UPDATE scan_jobs SET status='running', payload_json=?, updated_at=? "
                "WHERE job_id=? AND status='queued'",
                (self._encode(payload), now, row["job_id"]),
            )
            return payload

    def requeue_interrupted(self) -> int:
        """Resume jobs left running by a terminated worker; its singleton lock is already held."""
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT job_id, payload_json FROM scan_jobs WHERE status='running'"
            ).fetchall()
            for row in rows:
                payload = json.loads(row["payload_json"])
                payload.update({
                    "status": "queued",
                    "stage": "resuming",
                    "worker_pid": None,
                    "error": None,
                    "error_type": None,
                    "updated": now,
                    "updated_at": now,
                })
                connection.execute(
                    "UPDATE scan_jobs SET status='queued', payload_json=?, updated_at=? "
                    "WHERE job_id=? AND status='running'",
                    (self._encode(payload), now, row["job_id"]),
                )
        return len(rows)

    def save(self, job: dict[str, Any]) -> None:
        now = time.time()
        payload = dict(job, updated_at=now)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT payload_json FROM scan_jobs WHERE job_id=?", (payload["job_id"],)
            ).fetchone()
            if current:
                persisted = json.loads(current["payload_json"])
                if persisted.get("cancel_requested"):
                    payload["cancel_requested"] = True
            connection.execute(
                "UPDATE scan_jobs SET status=?, payload_json=?, updated_at=? WHERE job_id=?",
                (payload["status"], self._encode(payload), now, payload["job_id"]),
            )

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM scan_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def find_active(self, source_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM scan_jobs WHERE source_key=? "
                "AND status IN ('queued','running') ORDER BY created_at DESC LIMIT 1",
                (source_key,),
            ).fetchone()
        return json.loads(row["payload_json"]) if row else None

    def request_cancel(self, job_id: str) -> bool:
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload_json, status FROM scan_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if not row or row["status"] not in self.ACTIVE:
                return False
            payload = json.loads(row["payload_json"])
            payload["cancel_requested"] = True
            payload["updated_at"] = now
            payload["updated"] = now
            connection.execute(
                "UPDATE scan_jobs SET payload_json=?, updated_at=? WHERE job_id=?",
                (self._encode(payload), now, job_id),
            )
        return True

    def heartbeat(self, job_id: str) -> bool:
        now = time.time()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload_json, status FROM scan_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if not row or row["status"] not in self.ACTIVE:
                return False
            payload = json.loads(row["payload_json"])
            payload["updated_at"] = now
            payload["updated"] = now
            cursor = connection.execute(
                "UPDATE scan_jobs SET payload_json=?, updated_at=? "
                "WHERE job_id=? AND status IN ('queued','running')",
                (self._encode(payload), now, job_id),
            )
            return cursor.rowcount == 1

    def is_cancel_requested(self, job_id: str) -> bool:
        job = self.get(job_id)
        return bool(job and job.get("cancel_requested"))

    def recover_job_if_stale(self, job_id: str, stale_after_seconds: int = 300) -> bool:
        now = time.time()
        cutoff = now - max(30, int(stale_after_seconds))
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload_json, status, updated_at FROM scan_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if (
                not row
                or row["status"] != "running"
                or row["updated_at"] >= cutoff
            ):
                return False
            payload = json.loads(row["payload_json"])
            payload.update({
                "status": "failed", "stage": "interrupted",
                "error": "فرآیند اجرای اسکن متوقف شده است؛ اسکن را دوباره اجرا کنید.",
                "error_type": "InterruptedScanJob", "updated_at": now,
            })
            connection.execute(
                "UPDATE scan_jobs SET status='failed', payload_json=?, updated_at=? WHERE job_id=?",
                (self._encode(payload), now, job_id),
            )
        return True

    def recover_interrupted(self, stale_after_seconds: int = 300) -> int:
        now = time.time()
        cutoff = now - max(30, int(stale_after_seconds))
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT job_id, payload_json FROM scan_jobs "
                "WHERE status='queued' OR (status='running' AND updated_at < ?)", (cutoff,)
            ).fetchall()
            for row in rows:
                payload = json.loads(row["payload_json"])
                payload.update({
                    "status": "failed", "stage": "interrupted",
                    "error": "فرآیند برنامه هنگام اجرای اسکن متوقف شد؛ اسکن را دوباره اجرا کنید.",
                    "error_type": "InterruptedScanJob", "updated_at": now,
                })
                connection.execute(
                    "UPDATE scan_jobs SET status='failed', payload_json=?, updated_at=? WHERE job_id=?",
                    (self._encode(payload), now, row["job_id"]),
                )
        return len(rows)
