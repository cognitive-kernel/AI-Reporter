"""Restart supervisor for the independent Windows scan Worker task."""
from datetime import datetime
from pathlib import Path
import os
import subprocess
import sys
import time


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    log_dir = project_root / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "worker-supervisor.log"
    os.chdir(project_root)

    while True:
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            log.write(
                f"[{datetime.now().astimezone().isoformat()}] "
                "Starting independent scan Worker.\n"
            )
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "app.worker"],
                    cwd=project_root,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    check=False,
                )
                log.write(
                    f"[{datetime.now().astimezone().isoformat()}] "
                    f"Worker process exited with code {result.returncode}; "
                    "supervisor will retry in 15s.\n"
                )
            except OSError as exc:
                log.write(
                    f"[{datetime.now().astimezone().isoformat()}] "
                    f"Worker could not be started ({type(exc).__name__}); "
                    "supervisor will retry in 30s.\n"
                )
                time.sleep(30)
                continue
        time.sleep(15)


if __name__ == "__main__":
    raise SystemExit(main())
