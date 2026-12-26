"""Keep integration tests from launching detached background processes."""
import os

os.environ.setdefault("AI_REPORTER_DISABLE_SCAN_WORKER", "1")
