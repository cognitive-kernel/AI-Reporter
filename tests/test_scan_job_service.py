import threading
import time

from app.jobs.scan_jobs import ScanJobStore
from app.services.scan_jobs import ScanJobService


def _running_job(service, job_id, source_key):
    service.store.create({"job_id": job_id, "status": "running"}, source_key)


def _wait_for_status(service, job_id, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = service.get(job_id)
        if job and job["status"] == expected:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job did not reach status {expected!r}")


def test_store_atomically_reuses_active_job(tmp_path):
    store = ScanJobStore(tmp_path / "jobs.sqlite3")
    first = {"job_id": "first", "status": "queued"}
    assert store.create_if_no_active(first, "source-a") is None
    duplicate = {"job_id": "second", "status": "queued"}
    active = store.create_if_no_active(duplicate, "source-a")
    assert active["job_id"] == "first"
    assert store.find_active("source-a")["job_id"] == "first"


def test_store_requeues_interrupted_worker_job_for_checkpoint_resume(tmp_path):
    store = ScanJobStore(tmp_path / "jobs.sqlite3")
    store.create(
        {"job_id": "stale", "status": "running", "stage": "data_profiling"},
        "source-a",
    )
    with store._connect() as connection:
        connection.execute(
            "UPDATE scan_jobs SET updated_at=?", (time.time() - 3600,)
        )

    assert store.requeue_interrupted() == 1
    job = store.get("stale")
    assert job["status"] == "queued"
    assert job["stage"] == "resuming"
    assert job["worker_pid"] is None


def test_service_persists_successful_job_result(tmp_path):
    service = ScanJobService(tmp_path / "jobs.sqlite3")
    _running_job(service, "job-success", "source-a")

    service.run_claimed(
        "job-success", lambda: {"snapshot_id": "snap-1"}
    )

    job = service.get("job-success")
    assert job["status"] == "succeeded"
    assert job["result"]["snapshot_id"] == "snap-1"


def test_service_cooperatively_cancels_running_job(tmp_path):
    service = ScanJobService(tmp_path / "jobs.sqlite3")
    _running_job(service, "job-cancel", "source-a")
    entered = threading.Event()
    release = threading.Event()

    def runner():
        entered.set()
        release.wait(2)
        service.publish({"stage": "cancel_checkpoint"})
        return {"should_not_complete": True}

    worker = threading.Thread(
        target=service.run_claimed, args=("job-cancel", runner)
    )
    worker.start()
    try:
        assert entered.wait(2)
        assert service.cancel("job-cancel") is True
        release.set()
        job = _wait_for_status(service, "job-cancel", "cancelled")
        assert job["status"] == "cancelled"
    finally:
        release.set()
        worker.join(timeout=3)


def test_cancellation_request_is_visible_across_service_instances(tmp_path):
    database = tmp_path / "shared-jobs.sqlite3"
    worker_service = ScanJobService(database)
    api_service = ScanJobService(database)
    _running_job(worker_service, "job-shared", "shared-source")
    entered = threading.Event()
    release = threading.Event()

    def runner():
        entered.set()
        release.wait(2)
        worker_service.publish({"stage": "next_checkpoint"})
        return {"unexpected": True}

    worker = threading.Thread(
        target=worker_service.run_claimed, args=("job-shared", runner)
    )
    worker.start()
    try:
        assert entered.wait(2)
        assert api_service.cancel("job-shared") is True
        release.set()
        job = _wait_for_status(worker_service, "job-shared", "cancelled")
        assert job["status"] == "cancelled"
    finally:
        release.set()
        worker.join(timeout=3)


def test_new_scan_reuses_active_job_until_worker_recovers_it(tmp_path):
    store = ScanJobStore(tmp_path / "stale-admission.sqlite3")
    store.create({"job_id": "old", "status": "running"}, "source-a")
    with store._connect() as connection:
        connection.execute(
            "UPDATE scan_jobs SET updated_at=?", (time.time() - 3600,)
        )

    active = store.create_if_no_active(
        {"job_id": "new", "status": "queued"}, "source-a"
    )
    assert active["job_id"] == "old"
    assert store.get("old")["status"] == "running"


def test_queued_job_survives_worker_restart_and_is_claimable(tmp_path):
    store = ScanJobStore(tmp_path / "queued-jobs.sqlite3")
    store.create({"job_id": "queued", "status": "queued"}, "source-a")

    assert store.requeue_interrupted() == 0
    claimed = store.claim_next(worker_pid=4321)
    assert claimed["job_id"] == "queued"
    assert claimed["status"] == "running"
