import json
import sqlite3

from app.jobs import ScanJobStore


def _create_legacy_database(path, records):
    with sqlite3.connect(path) as database:
        database.execute(
            "CREATE TABLE scan_jobs (job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)"
        )
        database.executemany(
            "INSERT INTO scan_jobs(job_id, payload, updated) VALUES (?, ?, ?)",
            [(job_id, json.dumps(payload), updated) for job_id, payload, updated in records],
        )


def test_legacy_scan_history_is_copied_to_separate_store_without_mutating_source(tmp_path):
    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    original = {
        "status": "running",
        "stage": "table_profiling",
        "source": {"host": "sql01", "port": 1433, "database": "Reporting"},
        "checked_tables": ["dbo.Orders"],
        "remaining_tables": ["dbo.OrderLines"],
        "events": [{"stage": "table_profiling", "message": "checkpoint saved"}],
    }
    _create_legacy_database(legacy_path, [("legacy-job", original, 1700000000)])

    store = ScanJobStore(target_path, legacy_path=legacy_path)
    migrated = store.get("legacy-job")

    assert migrated["status"] == "failed"
    assert migrated["stage"] == "table_profiling"
    assert migrated["source_key"] == "sql01:1433/reporting"
    assert migrated["checked_tables"] == ["dbo.Orders"]
    assert migrated["remaining_tables"] == ["dbo.OrderLines"]
    assert migrated["events"] == original["events"]
    assert "checkpoint" in migrated["error"]

    with sqlite3.connect(legacy_path) as database:
        columns = {row[1] for row in database.execute("PRAGMA table_info(scan_jobs)")}
        payload = json.loads(database.execute(
            "SELECT payload FROM scan_jobs WHERE job_id='legacy-job'"
        ).fetchone()[0])
    assert columns == {"job_id", "payload", "updated"}
    assert payload == original
    assert target_path.is_file()


def test_legacy_serializable_task_is_requeued_for_worker_resume(tmp_path):
    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    payload = {
        "status": "running",
        "task_type": "registered_source_scan",
        "task_payload": {"source_id": "source-1"},
        "source_key": "source-1",
        "stage": "table_profiling",
    }
    _create_legacy_database(legacy_path, [("resumable-job", payload, 1700000000)])

    store = ScanJobStore(target_path, legacy_path=legacy_path)

    assert store.get("resumable-job")["status"] == "queued"
    assert store.get("resumable-job")["task_payload"] == {"source_id": "source-1"}


def test_legacy_scan_migration_is_idempotent(tmp_path):
    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    _create_legacy_database(legacy_path, [
        ("legacy-job", {"status": "completed", "checked_tables": ["dbo.T"]}, 1700000000)
    ])

    ScanJobStore(target_path, legacy_path=legacy_path)
    ScanJobStore(target_path, legacy_path=legacy_path)

    with sqlite3.connect(target_path) as database:
        assert database.execute("SELECT COUNT(*) FROM scan_jobs").fetchone()[0] == 1


def test_current_scan_job_schema_is_copied_without_losing_worker_payload(tmp_path):
    legacy_path = tmp_path / "knowledge.sqlite3"
    target_path = tmp_path / "scan_jobs.sqlite3"
    payload = {
        "job_id": "current-job",
        "source_key": "source-1",
        "task_type": "registered_source_scan",
        "task_payload": {"source_id": "source-1"},
        "status": "running",
        "stage": "table_profiling",
        "checked_tables": ["dbo.Orders"],
    }
    with sqlite3.connect(legacy_path) as database:
        database.execute(
            "CREATE TABLE scan_jobs ("
            "job_id TEXT PRIMARY KEY, source_key TEXT NOT NULL, status TEXT NOT NULL, "
            "payload_json TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)"
        )
        database.execute(
            "INSERT INTO scan_jobs VALUES (?, ?, ?, ?, ?, ?)",
            ("current-job", "source-1", "running", json.dumps(payload), 1700000000, 1700000100),
        )

    store = ScanJobStore(target_path, legacy_path=legacy_path)
    migrated = store.get("current-job")

    assert migrated["status"] == "running"
    assert migrated["task_type"] == "registered_source_scan"
    assert migrated["task_payload"] == {"source_id": "source-1"}
    assert migrated["checked_tables"] == ["dbo.Orders"]
