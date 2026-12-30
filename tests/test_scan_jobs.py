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



def test_existing_modern_scan_database_is_migrated_without_losing_original_rows(tmp_path):
    import json
    import sqlite3

    path = tmp_path / "scan_jobs.sqlite3"
    payload = {
        "job_id": "modern-job",
        "source_key": "sql01:1433/reporting",
        "status": "running",
        "stage": "table_profiling",
        "task_type": "registered_source_scan",
        "task_payload": {"source_id": "source-1"},
        "checked_tables": ["dbo.Orders"],
    }
    with sqlite3.connect(path) as database:
        database.execute(
            "CREATE TABLE scan_jobs ("
            "job_id TEXT PRIMARY KEY, source_key TEXT NOT NULL, status TEXT NOT NULL, "
            "payload_json TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        database.execute(
            "CREATE INDEX ix_scan_jobs_source_status ON scan_jobs(source_key, status)"
        )
        database.execute(
            "INSERT INTO scan_jobs VALUES (?, ?, ?, ?, ?, ?)",
            (
                "modern-job", "sql01:1433/reporting", "running",
                json.dumps(payload), 1700000000.0, 1700000100.0,
            ),
        )

    store = ScanJobStore(path)
    migrated = store.get("modern-job")

    assert migrated["job_id"] == "modern-job"
    assert migrated["task_payload"] == {"source_id": "source-1"}
    assert migrated["checked_tables"] == ["dbo.Orders"]
    assert migrated["status"] == "interrupted"

    with sqlite3.connect(path) as database:
        archived = database.execute(
            "SELECT job_id, source_key, status, payload_json, created_at, updated_at "
            "FROM scan_jobs_schema_v2_archive WHERE job_id='modern-job'"
        ).fetchone()
        current = database.execute(
            "SELECT job_id, payload, updated FROM scan_jobs WHERE job_id='modern-job'"
        ).fetchone()

    assert archived == (
        "modern-job", "sql01:1433/reporting", "running",
        json.dumps(payload), 1700000000.0, 1700000100.0,
    )
    assert current[0] == "modern-job"
    assert json.loads(current[1])["task_payload"] == {"source_id": "source-1"}
    # The copied running job is transitioned to interrupted at store startup,
    # so its active-record timestamp advances; the untouched archive preserves
    # the original timestamp asserted above.
    assert current[2] >= 1700000100.0


def test_existing_unknown_scan_database_schema_is_not_modified(tmp_path):
    import sqlite3
    import pytest

    path = tmp_path / "scan_jobs.sqlite3"
    with sqlite3.connect(path) as database:
        database.execute("CREATE TABLE scan_jobs (id TEXT PRIMARY KEY, details TEXT)")

    with pytest.raises(RuntimeError, match="Unsupported scan_jobs database schema"):
        ScanJobStore(path)

    with sqlite3.connect(path) as database:
        columns = {row[1] for row in database.execute("PRAGMA table_info(scan_jobs)")}
    assert columns == {"id", "details"}



def test_scan_worker_persists_completed_result(tmp_path, monkeypatch):
    import app.main as main

    jobs = ScanJobStore(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(main, "_scan_jobs", jobs)
    jobs["completed-job"] = {
        "job_id": "completed-job", "status": "queued", "stage": "queued",
    }

    main._run_scan_job("completed-job", lambda: {"snapshot_id": "snapshot-1"})

    job = jobs.get("completed-job")
    assert job["status"] == "completed"
    assert job["stage"] == "completed"
    assert job["result"] == {"snapshot_id": "snapshot-1"}
    assert job["error"] is None


def test_scan_worker_persists_failure(tmp_path, monkeypatch):
    import app.main as main

    jobs = ScanJobStore(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(main, "_scan_jobs", jobs)
    jobs["failed-job"] = {
        "job_id": "failed-job", "status": "queued", "stage": "queued",
    }

    def fail():
        raise RuntimeError("controlled worker failure")

    main._run_scan_job("failed-job", fail)

    job = jobs.get("failed-job")
    assert job["status"] == "failed"
    assert job["stage"] == "failed"
    assert job["error"] == "controlled worker failure"
    assert job["error_type"] == "RuntimeError"



def test_modern_legacy_scan_jobs_are_copied_read_only(tmp_path):
    import json
    import sqlite3

    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    payload = {
        "job_id": "legacy-modern-1",
        "source_key": "sql01:1433/reporting",
        "status": "completed",
        "stage": "completed",
        "result": {"snapshot_id": "snapshot-7"},
    }
    encoded = json.dumps(payload)
    with sqlite3.connect(legacy_path) as db:
        db.execute(
            "CREATE TABLE scan_jobs ("
            "job_id TEXT PRIMARY KEY, source_key TEXT NOT NULL, status TEXT NOT NULL, "
            "payload_json TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO scan_jobs VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-modern-1", payload["source_key"], "completed", encoded,
             1700000000.0, 1700000100.0),
        )

    store = ScanJobStore(target_path, legacy_path=legacy_path)

    assert store.get("legacy-modern-1") == payload
    with sqlite3.connect(legacy_path) as db:
        row = db.execute(
            "SELECT job_id, status, payload_json, updated_at FROM scan_jobs"
        ).fetchone()
    assert row == (
        "legacy-modern-1", "completed", encoded, 1700000100.0,
    )
