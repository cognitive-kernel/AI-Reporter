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


def test_scan_worker_is_not_a_daemon_thread(tmp_path, monkeypatch):
    import app.main as main

    monkeypatch.setattr(main, "_scan_jobs", ScanJobStore(tmp_path / "jobs.sqlite3"))
    captured = {}

    class FakeThread:
        def __init__(self, *, target, args, daemon, name):
            captured["daemon"] = daemon
            captured["target"] = target
            captured["args"] = args

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(main.threading, "Thread", FakeThread)

    result = main._start_scan_job(lambda: {"ok": True})

    assert result["status"] == "queued"
    assert captured["daemon"] is False
    assert captured["started"] is True



def test_legacy_scan_jobs_are_copied_without_changing_source_database(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    payload = {"job_id": "legacy-1", "status": "completed", "stage": "completed"}

    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE scan_jobs (job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO scan_jobs(job_id, payload, updated) VALUES(?,?,?)",
            ("legacy-1", json.dumps(payload), 123.0),
        )

    store = ScanJobStore(target_path, legacy_path=legacy_path)

    assert store.get("legacy-1") == payload
    with sqlite3.connect(legacy_path) as db:
        assert db.execute("SELECT COUNT(*) FROM scan_jobs").fetchone()[0] == 1
        assert db.execute("SELECT payload FROM scan_jobs WHERE job_id='legacy-1'").fetchone()[0] == json.dumps(payload)


def test_legacy_running_scan_is_restored_as_interrupted(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    payload = {"job_id": "legacy-running", "status": "running", "stage": "profiling"}

    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE scan_jobs (job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO scan_jobs(job_id, payload, updated) VALUES(?,?,?)",
            ("legacy-running", json.dumps(payload), 123.0),
        )

    store = ScanJobStore(target_path, legacy_path=legacy_path)

    assert store.get("legacy-running")["status"] == "interrupted"
    with sqlite3.connect(legacy_path) as db:
        assert json.loads(db.execute(
            "SELECT payload FROM scan_jobs WHERE job_id='legacy-running'"
        ).fetchone()[0])["status"] == "running"
