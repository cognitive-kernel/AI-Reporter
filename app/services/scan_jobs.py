"""Application service coordinating durable scan jobs and worker execution."""
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from app.jobs import ScanJobStore
from app.contracts import ScanJobState
from app.observability import observe_scan_job


class ScanJobCancelled(RuntimeError):
    pass


class ScanJobTimeout(RuntimeError):
    pass


class ScanJobService:
    def __init__(self, database_path: str | Path, max_workers: int = 2, timeout_seconds: int = 14400):
        self.store = ScanJobStore(database_path)
        self.timeout_seconds = max(60, int(timeout_seconds))
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="ai-reporter-scan"
        )
        self._context = threading.local()
        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}

    def publish(self, event: dict[str, Any]) -> None:
        job_id = getattr(self._context, "job_id", None)
        cancel_event = self._cancel_events.get(job_id) if job_id else None
        if (cancel_event and cancel_event.is_set()) or (
            job_id and self.store.is_cancel_requested(job_id)
        ):
            raise ScanJobCancelled("اسکن به درخواست کاربر لغو شد.")
        started = getattr(self._context, "started_at", None)
        if started is not None and time.monotonic() - started > self.timeout_seconds:
            raise ScanJobTimeout("مهلت مجاز اجرای اسکن به پایان رسید.")
        callback = getattr(self._context, "progress_callback", None)
        if callback:
            callback(event)

    def _update(self, job_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            job = self.store.get(job_id)
            if not job:
                return
            if event.get("table_queue") is not None:
                job["remaining_tables"] = list(event["table_queue"])
                job["total_tables"] = int(event.get("total_tables") or len(job["remaining_tables"]))
            current = event.get("current_table")
            if current:
                job["current_table"] = current
            completed = event.get("completed_table")
            if completed:
                remaining = job.get("remaining_tables", [])
                try:
                    remaining.remove(completed)
                except ValueError:
                    pass
                job.setdefault("checked_tables", []).append(completed)
                job["current_table"] = None
            job.update({key: value for key, value in event.items()
                        if key not in {"table_queue", "current_table"}})
            if event.get("message"):
                job.setdefault("events", []).append({
                    "stage": event.get("stage", job.get("stage")),
                    "message": str(event["message"])[:500],
                    "event_type": event.get("event_type", "progress"),
                    "updated": time.time(),
                })
                job["events"] = job["events"][-250:]
            job["checked_table_count"] = len(job.get("checked_tables", []))
            job["remaining_table_count"] = len(job.get("remaining_tables", []))
            job["updated"] = time.time()
            self.store.save(job)

    def _heartbeat(self, job_id: str, stop: threading.Event) -> None:
        while not stop.wait(30):
            if not self.store.heartbeat(job_id):
                return

    def _run(self, job_id: str, runner: Callable[[], Any]) -> None:
        self._context.job_id = job_id
        self._context.started_at = time.monotonic()
        self._context.progress_callback = lambda event: self._update(job_id, event)
        heartbeat_stop = threading.Event()
        heartbeat_thread = threading.Thread(
            target=self._heartbeat, args=(job_id, heartbeat_stop),
            name=f"scan-heartbeat-{job_id[:8]}", daemon=True,
        )
        heartbeat_thread.start()
        try:
            self.publish({"stage": "starting", "status": "running"})
            result = runner()
            if self.store.is_cancel_requested(job_id) or (
                self._cancel_events.get(job_id) and self._cancel_events[job_id].is_set()
            ):
                self._finish(job_id, "cancelled", "cancelled", error="اسکن به درخواست کاربر لغو شد.")
            else:
                self._finish(job_id, "succeeded", "completed", result=result, error=None)
        except ScanJobCancelled as exc:
            self._finish(job_id, "cancelled", "cancelled", error=str(exc))
        except ScanJobTimeout as exc:
            self._finish(job_id, "failed", "failed", error=str(exc), error_type="ScanJobTimeout")
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            self._finish(
                job_id, "failed", "failed", error=str(detail or exc),
                error_type=type(exc).__name__,
            )
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=1)
            self._context.progress_callback = None
            self._context.job_id = None
            self._context.started_at = None
            self._cancel_events.pop(job_id, None)

    def _finish(self, job_id: str, status: str, stage: str, **fields: Any) -> None:
        with self._lock:
            job = self.store.get(job_id)
            if not job:
                return
            finished_at = time.time()
            job.update({"status": status, "stage": stage, **fields, "updated": finished_at})
            self.store.save(job)
            created_at = float(job.get("created_at") or finished_at)
            observe_scan_job(status, (finished_at - created_at) * 1000)

    def start_task(
        self, task_type: str, task_payload: dict[str, Any], source_key: str,
        secret_store=None, secret: str | None = None,
    ) -> dict[str, Any]:
        """Queue a restart-safe task description instead of a process-local callable."""
        job_id = uuid.uuid4().hex
        job = {
            "job_id": job_id,
            "source_key": source_key,
            "task_type": str(task_type),
            "task_payload": dict(task_payload),
            "status": "queued",
            "stage": "queued",
            "checked_tables": [],
            "remaining_tables": [],
            "checked_table_count": 0,
            "remaining_table_count": 0,
            "total_tables": 0,
            "events": [],
            "attempt": 0,
            "updated": time.time(),
        }
        secret_saved = False
        try:
            if secret_store is not None and secret:
                secret_store.set(job_id, secret)
                secret_saved = True
            active = self.store.enqueue(job, source_key)
            reused = active["job_id"] != job_id
            if reused and secret_saved:
                secret_store.delete(job_id)
            return {
                "job_id": active["job_id"],
                "status": active["status"],
                "reused": reused,
            }
        except Exception:
            if secret_saved:
                try:
                    secret_store.delete(job_id)
                except Exception:
                    pass
            raise

    def run_claimed(self, job_id: str, runner: Callable[[], Any]) -> None:
        """Execute a task claimed by the independent worker process."""
        self._run(job_id, runner)

    def start(self, runner: Callable[[], Any], source_key: str) -> dict[str, Any]:
        job_id = uuid.uuid4().hex
        job = {
            "job_id": job_id, "source_key": source_key,
            "status": "queued", "stage": "queued",
            "checked_tables": [], "remaining_tables": [],
            "checked_table_count": 0, "remaining_table_count": 0,
            "total_tables": 0, "events": [], "updated": time.time(),
        }
        with self._lock:
            active = self.store.create_if_no_active(job, source_key)
            if active:
                return {"job_id": active["job_id"], "status": active["status"], "reused": True}
            self._cancel_events[job_id] = threading.Event()
        self._executor.submit(self._run, job_id, runner)
        return {"job_id": job_id, "status": "queued"}

    def cancel(self, job_id: str) -> bool:
        if not self.store.request_cancel(job_id):
            return False
        event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()
        return True

    def get(self, job_id: str) -> dict[str, Any] | None:
        job = self.store.get(job_id)
        if job is None:
            return None
        if len(str(job.get("error") or "")) > 4000:
            job["error"] = str(job["error"])[:4000]
        return ScanJobState.model_validate(job).model_dump(mode="json")

    def shutdown(self, wait: bool = True) -> None:
        """Stop accepting work and allow active jobs to finish cooperatively."""
        self._executor.shutdown(wait=wait, cancel_futures=False)
