"""Detached, restart-safe worker for long-running SQL Server scan tasks."""
import logging
from logging.handlers import RotatingFileHandler
import os
import time
from pathlib import Path


def _acquire_singleton_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _build_runner(job, application):
    task_type = job.get("task_type")
    payload = job.get("task_payload") or {}
    resume = int(job.get("attempt") or 1) > 1
    if task_type == "registered_source_scan":
        return lambda: application.state.scan_registered_source(
            str(payload["source_id"]),
            force_rebuild=bool(payload.get("force_rebuild")),
            max_inference_batches=payload.get("max_inference_batches"),
            resume=resume,
        )
    if task_type == "database_scan":
        from app.contracts.requests import ConnectionRequest
        password = application.state.source_credentials.get(job["job_id"])
        if not password:
            raise RuntimeError("رمز اتصال اسکن در مخزن امن سیستم‌عامل موجود نیست.")
        request = ConnectionRequest(**payload["connection"], password=password)
        return lambda: application.state.scan_database(request, resume=resume)
    raise RuntimeError(f"Unsupported persisted scan task type: {task_type!r}")


def main():
    root = Path(__file__).resolve().parents[1]
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ai_reporter.scan_worker")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            data_dir / "scan-worker.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(message)s"
        ))
        logger.addHandler(handler)
    lock = _acquire_singleton_lock(data_dir / "scan-worker.lock")
    if lock is None:
        logger.info("A scan worker already owns the singleton lock.")
        return

    from app.main import app, scan_jobs

    store = scan_jobs.store
    recovered = store.requeue_interrupted()
    logger.info("Worker started; recovered %s interrupted scan jobs.", recovered)

    while True:
        job = None
        try:
            job = store.claim_next(os.getpid())
            if job is None:
                time.sleep(2)
                continue
            logger.info(
                "Claimed scan job %s (attempt %s, type %s).",
                job["job_id"], job.get("attempt"), job.get("task_type"),
            )
            try:
                runner = _build_runner(job, app)
            except Exception as exc:
                scan_jobs._finish(
                    job["job_id"], "failed", "failed",
                    error=str(exc), error_type=type(exc).__name__,
                )
            else:
                scan_jobs.run_claimed(job["job_id"], runner)

            completed = store.get(job["job_id"]) or {}
            if completed.get("status") in {"succeeded", "failed", "cancelled"}:
                if job.get("task_type") == "database_scan":
                    try:
                        app.state.source_credentials.delete(job["job_id"])
                    except Exception:
                        logger.exception("Could not remove completed scan credential.")
        except Exception:
            logger.exception("Unhandled scan worker loop error.")
            time.sleep(3)


if __name__ == "__main__":
    main()
