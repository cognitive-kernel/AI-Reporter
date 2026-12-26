"""Windows Task Scheduler entrypoint for the persistent local API.

The API runs in this process (not as a child of PowerShell), and stdout/stderr
are redirected before Uvicorn configures its logging handlers.
"""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
import os
import time

import uvicorn


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    log_dir = project_root / "data" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "api.log"

    os.chdir(project_root)
    os.environ["AI_REPORTER_DISABLE_SCAN_WORKER"] = "1"

    while True:
        restart_delay = 5
        with log_path.open("a", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                print(
                    f"[{datetime.now().astimezone().isoformat()}] "
                    "Starting AI-Reporter API.",
                    flush=True,
                )
                try:
                    uvicorn.run(
                        "app.main:app",
                        host="127.0.0.1",
                        port=8765,
                        log_level="info",
                    )
                except KeyboardInterrupt:
                    print(
                        f"[{datetime.now().astimezone().isoformat()}] "
                        "API supervisor received an interactive stop request.",
                        flush=True,
                    )
                    return 0
                except SystemExit as exc:
                    # Uvicorn uses SystemExit for some startup failures, including
                    # an address/port bind conflict. Keep the supervisor alive so
                    # it can start the API after the existing listener exits.
                    restart_delay = 30
                    print(
                        f"[{datetime.now().astimezone().isoformat()}] "
                        f"AI-Reporter API exited with code {exc.code!r}; "
                        f"restarting in {restart_delay}s.",
                        flush=True,
                    )
                except Exception as exc:
                    restart_delay = 30
                    print(
                        f"[{datetime.now().astimezone().isoformat()}] "
                        f"AI-Reporter API crashed: {type(exc).__name__}; "
                        f"restarting in {restart_delay}s.",
                        flush=True,
                    )
                else:
                    print(
                        f"[{datetime.now().astimezone().isoformat()}] "
                        f"AI-Reporter API exited; restarting in {restart_delay}s.",
                        flush=True,
                    )
        time.sleep(restart_delay)


if __name__ == "__main__":
    raise SystemExit(main())
