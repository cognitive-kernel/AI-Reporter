"""Independent, single-host worker for durable SQL Server scan jobs."""
from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import time
from pathlib import Path

from app.config import get_settings


logger = logging.getLogger("ai_reporter.worker")
_STOP = False


def _stop_worker(_signum, _frame):
    global _STOP
    _STOP = True


class WorkerLock:
    """Cross-platform process lock; only one worker may claim jobs for a local SQLite DB."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        self.handle.seek(0, os.SEEK_END)
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.handle.close()
            self.handle = None
            return False

    def release(self):
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


def _build_runner(job, app, default_credentials):
    task_type = job.get("task_type")
    payload = dict(job.get("task_payload") or {})
    resume = bool(job.get("table_profile_initialized"))
    resume_concepts = bool(job.get("concept_inference_initialized"))
    resume_view = bool(job.get("view_profile_initialized"))
    if task_type == "database_scan":
        from app.contracts.requests import ConnectionRequest

        password = default_credentials.get(job["job_id"])
        if not password:
            raise RuntimeError("اعتبارنامه امن اسکن برای ادامه کار پیدا نشد.")
        connection_payload = dict(payload.get("connection") or payload)
        connection_payload["password"] = password
        request = ConnectionRequest.model_validate(connection_payload)
        return lambda: app.state.scan_database(
            request, resume=resume, resume_concepts=resume_concepts,
            resume_view=resume_view,
        ), True
    if task_type == "registered_source_scan":
        payload.update({
            "resume": resume,
            "resume_concepts": resume_concepts,
            "resume_view": resume_view,
        })
        return lambda: app.state.scan_registered_source(**payload), False
    raise RuntimeError(f"Unknown persisted scan task type: {task_type!r}")


def run_worker(poll_interval: float = 2.0, once: bool = False) -> int:
    global _STOP
    settings = get_settings()
    log_dir = Path(settings.knowledge_db_path).expanduser().resolve().parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(
                log_dir / "worker.log", maxBytes=5 * 1024 * 1024,
                backupCount=3, encoding="utf-8",
            ),
        ],
    )

    from app.main import app, default_credentials, scan_jobs

    lock = WorkerLock(Path(settings.knowledge_db_path).with_suffix(".worker.lock"))
    if not lock.acquire():
        logger.info("Another AI-Reporter worker already owns the worker lock.")
        return 0

    signal.signal(signal.SIGINT, _stop_worker)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop_worker)

    try:
        recovered = scan_jobs.store.requeue_interrupted()
        if recovered:
            logger.warning("Re-queued %s interrupted scan job(s) from durable state.", recovered)

        while not _STOP:
            job = scan_jobs.store.claim_next(os.getpid())
            if job is None:
                if once:
                    return 0
                time.sleep(max(0.25, poll_interval))
                continue

            job_id = job["job_id"]
            logger.info("Claimed scan job %s (attempt %s).", job_id, job.get("attempt", 1))
            try:
                runner, has_ephemeral_credential = _build_runner(
                    job, app, default_credentials
                )
                scan_jobs.run_claimed(job_id, runner)
                finished = scan_jobs.store.get(job_id) or {}
                if has_ephemeral_credential and finished.get("status") in {
                    "succeeded", "failed", "cancelled",
                }:
                    default_credentials.delete(job_id)
                logger.info(
                    "Scan job %s finished with status=%s.",
                    job_id, finished.get("status", "unknown"),
                )
            except Exception as exc:
                logger.exception("Could not execute scan job %s: %s", job_id, type(exc).__name__)
                scan_jobs._finish(
                    job_id, "failed", "failed",
                    error=f"اجرای وظیفه اسکن ناموفق بود ({type(exc).__name__}).",
                    error_type=type(exc).__name__,
                )

            if once:
                return 0
        return 0
    finally:
        scan_jobs.shutdown(wait=False)
        lock.release()


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Reporter durable scan worker")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--once", action="store_true", help="process at most one queued job")
    args = parser.parse_args()
    return run_worker(poll_interval=args.poll_interval, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
