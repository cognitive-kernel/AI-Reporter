"""Launch the scan worker independently of the API and PowerShell lifetime."""
import os
import subprocess
import sys
from pathlib import Path


def ensure_scan_worker() -> int | None:
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AI_REPORTER_DISABLE_SCAN_WORKER") == "1":
        return None
    root = Path(__file__).resolve().parents[1]
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "scan-worker.log"
    log_handle = log_path.open("a", encoding="utf-8")
    environment = os.environ.copy()
    existing_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = (
        str(root) if not existing_pythonpath
        else str(root) + os.pathsep + existing_pythonpath
    )
    flags = 0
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
            [sys.executable, "-m", "app.scan_worker"],
            **options,
        )
        return process.pid
    finally:
        log_handle.close()
