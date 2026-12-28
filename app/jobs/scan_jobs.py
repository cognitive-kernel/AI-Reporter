"""Durable scan-job state for local and service deployments."""
import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


class ScanJobStore:
    ACTIVE = {"queued", "running"}

    def __init__(self, database_path: str | Path, legacy_path: str | Path | None = None):
        self.path = Path(database_path).expanduser().resolve()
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
        if legacy_path is not None:
            self._copy_legacy_jobs(Path(legacy_path))

    def _copy_legacy_jobs(self, legacy_path: Path) -> None:
        """Copy scan history from knowledge.sqlite3 without changing its source."""
        try:
            source_path = legacy_path.expanduser().resolve()
            if source_path == self.path or not source_path.is_file():
                return

            with sqlite3.connect(
                source_path.as_uri() + "?mode=ro", uri=True, timeout=10
            ) as legacy:
                exists = legacy.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_jobs'"
                ).fetchone()
                if not exists:
                    return
                columns = {
                    row[1] for row in legacy.execute("PRAGMA table_info(scan_jobs)").fetchall()
                }
                modern_columns = {
                    "job_id", "source_key", "status", "payload_json", "created_at", "updated_at",
                }

                if modern_columns.issubset(columns):
                    rows = legacy.execute(
                        "SELECT job_id, source_key, status, payload_json, created_at, updated_at "
                        "FROM scan_jobs ORDER BY created_at, job_id"
                    ).fetchall()
                    schema = "modern"
                elif {"job_id", "payload", "updated"}.issubset(columns):
                    rows = legacy.execute(
                        "SELECT job_id, payload, updated FROM scan_jobs ORDER BY updated, job_id"
                    ).fetchall()
                    schema = "legacy"
                else:
                    logger.info(
                        "Legacy scan history schema is unsupported; source database was left untouched."
                    )
                    return

            migrated = []
            if schema == "modern":
                for job_id, source_key, status, raw_payload, created_at, updated_at in rows:
                    try:
                        payload = json.loads(raw_payload)
                        created = float(created_at)
                        updated = float(updated_at)
                    except (TypeError, ValueError):
                        logger.warning(
                            "Skipped one malformed persisted scan record; source database was left untouched."
                        )
                        continue
                    if not isinstance(payload, dict) or not str(source_key or "").strip():
                        continue
                    status = str(status)
                    if status not in {"queued", "running", "succeeded", "failed", "cancelled", "completed"}:
                        status = "failed"
                    payload.update({
                        "job_id": str(job_id),
                        "source_key": str(source_key),
                        "status": status,
                        "created_at": created,
                        "updated": updated,
                        "updated_at": updated,
                    })
                    migrated.append((
                        str(job_id), str(source_key), status,
                        self._encode(payload), created, updated,
                    ))
            else:
                for job_id, raw_payload, raw_updated in rows:
                    try:
                        payload = json.loads(raw_payload)
                    except (TypeError, ValueError):
                        logger.warning(
                            "Skipped one malformed legacy scan record; source database was left untouched."
                        )
                        continue
                    if not isinstance(payload, dict):
                        continue

                    now = time.time()
                    try:
                        updated = float(raw_updated)
                    except (TypeError, ValueError):
                        updated = now
                    try:
                        created = float(payload.get("created_at") or updated)
                    except (TypeError, ValueError):
                        created = updated

                    source_info = payload.get("source") or payload.get("connection") or {}
                    if not isinstance(source_info, dict):
                        source_info = {}
                    host = str(
                        source_info.get("host") or payload.get("host") or ""
                    ).strip().casefold()
                    database = str(
                        source_info.get("database") or payload.get("database") or ""
                    ).strip().casefold()
                    port = source_info.get("port") or payload.get("port") or 1433
                    source_key = str(
                        payload.get("source_key")
                        or (
                            f"{host}:{port}/{database}"
                            if host and database else f"legacy:{job_id}"
                        )
                    )

                    old_status = str(payload.get("status") or "interrupted").casefold()
                    has_resumable_task = (
                        isinstance(payload.get("task_type"), str)
                        and isinstance(payload.get("task_payload"), dict)
                    )
                    if old_status in {"succeeded", "completed"}:
                        status = "succeeded"
                    elif old_status == "failed":
                        status = "failed"
                    elif old_status == "cancelled":
                        status = "cancelled"
                    elif has_resumable_task:
                        status = "queued"
                    else:
                        status = "failed"
                        payload["error"] = payload.get("error") or (
                            "وضعیت اسکن قدیمی بازیابی شد؛ برای ادامه از checkpointهای ذخیره‌شده، "
                            "یک اسکن جدید اجرا کنید."
                        )
                        payload["error_type"] = payload.get("error_type") or "LegacyScanState"

                    checked_tables = payload.get("checked_tables")
                    remaining_tables = payload.get("remaining_tables")
                    events = payload.get("events")
                    payload.update({
                        "job_id": str(job_id),
                        "source_key": source_key,
                        "status": status,
                        "stage": payload.get("stage") or (
                            "resuming" if status == "queued" else "interrupted"
                        ),
                        "created_at": created,
                        "updated": updated,
                        "updated_at": updated,
                        "checked_tables": checked_tables if isinstance(checked_tables, list) else [],
                        "remaining_tables": remaining_tables if isinstance(remaining_tables, list) else [],
                        "events": events if isinstance(events, list) else [],
                    })
                    migrated.append((
                        str(job_id), source_key, status,
                        self._encode(payload), created, updated,
                    ))

            if migrated:
                with self._lock, self._connect() as connection:
                    connection.executemany(
                        "INSERT OR IGNORE INTO scan_jobs "
                        "(job_id, source_key, status, payload_json, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        migrated,
                    )
                logger.info(
                    "Copied %s legacy scan record(s) into %s.",
                    len(migrated), self.path.name,
                )
        except (OSError, sqlite3.Error) as exc:
            logger.warning(
                "Legacy scan history could not be copied (%s); source database was left untouched.",
                type(exc).__name__,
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
            if row:
                return json.loads(row["payload_json"])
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
                "status": "queued",
                "stage": "resuming",
                "worker_pid": None,
                "error": None,
                "error_type": None,
                "updated": now,
                "updated_at": now,
            })
            connection.execute(
                "UPDATE scan_jobs SET status='queued', payload_json=?, updated_at=? WHERE job_id=?",
                (self._encode(payload), now, job_id),
            )
        return True

    def recover_interrupted(self, stale_after_seconds: int = 300) -> int:
        """Compatibility alias: requeue interrupted work instead of failing it."""
        return self.requeue_interrupted()
