"""Windows Task Scheduler entrypoint for the persistent local API.

The API runs in this process (not as a child of PowerShell), and stdout/stderr
are redirected before Uvicorn configures its logging handlers.
"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
import os

import uvicorn


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    log_dir = project_root / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "api.log"

    os.chdir(project_root)
    os.environ["AI_REPORTER_DISABLE_SCAN_WORKER"] = "1"

    with log_path.open("a", encoding="utf-8", buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            print(f"[{datetime.now().astimezone().isoformat()}] Starting AI-Reporter API.", flush=True)
            try:
                uvicorn.run(
                    "app.main:app",
                    host="127.0.0.1",
                    port=8765,
                    log_level="info",
                )
            except BaseException as exc:
                print(
                    f"[{datetime.now().astimezone().isoformat()}] "
                    f"AI-Reporter API stopped: {type(exc).__name__}.",
                    flush=True,
                )
                raise
            else:
                print(
                    f"[{datetime.now().astimezone().isoformat()}] "
                    "AI-Reporter API stopped normally.",
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
