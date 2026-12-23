import threading
import time

from app.jobs.scan_jobs import ScanJobStore
from app.services.scan_jobs import ScanJobService


def test_store_atomically_reuses_active_job(tmp_path):
    store = ScanJobStore(tmp_path / "jobs.sqlite3")
    first = {"job_id": "first", "status": "queued"}
    assert store.create_if_no_active(first, "source-a") is None
    duplicate = {"job_id": "second", "status": "queued"}
    active = store.create_if_no_active(duplicate, "source-a")
    assert active["job_id"] == "first"
    assert store.find_active("source-a")["job_id"] == "first"


def test_store_recovers_stale_interrupted_jobs(tmp_path):
    store = ScanJobStore(tmp_path / "jobs.sqlite3")
    store.create({"job_id": "stale", "status": "running"}, "source-a")
    with store._connect() as connection:
        connection.execute("UPDATE scan_jobs SET updated_at=?", (time.time() - 3600,))
    assert store.recover_interrupted(stale_after_seconds=30) == 1
    job = store.get("stale")
    assert job["status"] == "failed"
    assert job["stage"] == "interrupted"


def test_service_persists_successful_job_result(tmp_path):
    service = ScanJobService(tmp_path / "jobs.sqlite3", max_workers=1)
    try:
        started = service.start(lambda: {"snapshot_id": "snap-1"}, "source-a")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = service.get(started["job_id"])
            if job and job["status"] == "succeeded":
                break
            time.sleep(0.01)
        assert job["status"] == "succeeded"
        assert job["result"]["snapshot_id"] == "snap-1"
    finally:
        service._executor.shutdown(wait=True)


def test_service_cooperatively_cancels_running_job(tmp_path):
    service = ScanJobService(tmp_path / "jobs.sqlite3", max_workers=1)
    entered = threading.Event()
    release = threading.Event()
    try:
        def runner():
            entered.set()
            release.wait(2)
            service.publish({"stage": "cancel_checkpoint"})
            return {"should_not_complete": True}

        started = service.start(runner, "source-a")
        assert entered.wait(2)
        assert service.cancel(started["job_id"]) is True
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = service.get(started["job_id"])
            if job and job["status"] == "cancelled":
                break
            time.sleep(0.01)
        assert job["status"] == "cancelled"
    finally:
        release.set()
        service._executor.shutdown(wait=True)


def test_cancellation_request_is_visible_across_service_instances(tmp_path):
    database = tmp_path / "shared-jobs.sqlite3"
    worker = ScanJobService(database, max_workers=1)
    api_worker = ScanJobService(database, max_workers=1)
    entered = threading.Event()
    release = threading.Event()
    try:
        def runner():
            entered.set()
            release.wait(2)
            worker.publish({"stage": "next_checkpoint"})
            return {"unexpected": True}

        started = worker.start(runner, "shared-source")
        assert entered.wait(2)
        assert api_worker.cancel(started["job_id"]) is True
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = worker.get(started["job_id"])
            if job and job["status"] == "cancelled":
                break
            time.sleep(0.01)
        assert job["status"] == "cancelled"
    finally:
        release.set()
        worker._executor.shutdown(wait=True)
        api_worker._executor.shutdown(wait=True)


def test_new_scan_replaces_stale_active_job(tmp_path):
    store = ScanJobStore(tmp_path / "stale-admission.sqlite3")
    store.create({"job_id": "old", "status": "running"}, "source-a")
    with store._connect() as connection:
        connection.execute("UPDATE scan_jobs SET updated_at=?", (time.time() - 3600,))
    replacement = {"job_id": "new", "status": "queued"}
    assert store.create_if_no_active(replacement, "source-a") is None
    assert store.get("old")["status"] == "failed"
    assert store.find_active("source-a")["job_id"] == "new"

def test_queued_job_is_not_mistaken_for_stale_while_service_is_running(tmp_path):
    store = ScanJobStore(tmp_path / "queued-jobs.sqlite3")
    store.create({"job_id": "queued", "status": "queued"}, "source-a")
    with store._connect() as connection:
        connection.execute("UPDATE scan_jobs SET updated_at=?", (time.time() - 3600,))
    active = store.create_if_no_active(
        {"job_id": "replacement", "status": "queued"}, "source-a"
    )
    assert active["job_id"] == "queued"


def test_startup_recovers_orphaned_queued_jobs(tmp_path):
    store = ScanJobStore(tmp_path / "orphaned-queue.sqlite3")
    store.create({"job_id": "orphaned", "status": "queued"}, "source-a")
    assert store.recover_interrupted(stale_after_seconds=30) == 1
    job = store.get("orphaned")
    assert job["status"] == "failed"
    assert job["error_type"] == "InterruptedScanJob"
