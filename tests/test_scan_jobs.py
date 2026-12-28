from app.scan_jobs import ScanJobStore


def test_scan_job_state_survives_store_recreation(tmp_path):
    path = tmp_path / "scan_jobs.sqlite3"
    first = ScanJobStore(path)
    first["job-1"] = {"job_id": "job-1", "status": "running", "stage": "profiling"}

    second = ScanJobStore(path)

    job = second.get("job-1")
    assert job["job_id"] == "job-1"
    assert job["status"] == "interrupted"
    assert job["stage"] == "interrupted"
    assert "پیش از تکمیل اسکن" in job["error"]


def test_completed_scan_job_remains_completed_after_restart(tmp_path):
    path = tmp_path / "scan_jobs.sqlite3"
    first = ScanJobStore(path)
    first["job-2"] = {"job_id": "job-2", "status": "completed", "stage": "completed"}

    second = ScanJobStore(path)

    assert second.get("job-2")["status"] == "completed"
