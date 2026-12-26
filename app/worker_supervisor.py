"""Supervise the detached scan worker independently of the API request lifecycle."""
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.jobs.worker_lock import WorkerLock


_monitor_lock = threading.Lock()
_monitor_thread = None


def _worker_lock_path(root: Path) -> Path:
    from app.config import get_settings

    database_path = Path(get_settings().knowledge_db_path)
    if not database_path.is_absolute():
        database_path = root / database_path
    return database_path.with_suffix(".worker.lock")


def ensure_scan_worker() -> int | None:
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AI_REPORTER_DISABLE_SCAN_WORKER") == "1":
        return None

    root = Path(__file__).resolve().parents[1]
    probe = WorkerLock(_worker_lock_path(root))
    if not probe.acquire():
        return None
    probe.release()

    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_handle = (data_dir / "scan-worker.log").open("a", encoding="utf-8")
    environment = os.environ.copy()
    existing_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        str(root) if not existing_pythonpath
        else str(root) + os.pathsep + existing_pythonpath
    )
    options = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
        "cwd": str(root),
        "env": environment,
        "close_fds": True,
    }
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        options["creationflags"] = flags
    else:
        options["start_new_session"] = True
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "app.worker"],
            **options,
        )
        return process.pid
    finally:
        log_handle.close()


def start_scan_worker_monitor(interval_seconds: int = 30) -> None:
    """Restart a crashed worker while the API is alive; the worker survives API shutdown."""
    global _monitor_thread
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AI_REPORTER_DISABLE_SCAN_WORKER") == "1":
        return
    with _monitor_lock:
        if _monitor_thread and _monitor_thread.is_alive():
            return

        try:
            ensure_scan_worker()
        except Exception:
            logging.getLogger("ai_reporter.worker_supervisor").exception(
                "Initial detached worker launch failed; monitor will retry."
            )

        def monitor():
            while True:
                time.sleep(max(5, int(interval_seconds)))
                try:
                    ensure_scan_worker()
                except Exception:
                    logging.getLogger("ai_reporter.worker_supervisor").exception(
                        "Detached worker launch failed; queued jobs remain durable in SQLite."
                    )

        _monitor_thread = threading.Thread(
            target=monitor, name="ai-reporter-worker-supervisor", daemon=True
        )
        _monitor_thread.start()
