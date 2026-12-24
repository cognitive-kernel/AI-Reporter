from types import SimpleNamespace

from app.jobs.scan_jobs import ScanJobStore
from app.worker import _build_runner


def test_worker_requeues_interrupted_job_and_claims_it(tmp_path):
    store = ScanJobStore(tmp_path / "jobs.sqlite3")
    store.create(
        {
            "job_id": "interrupted",
            "status": "running",
            "stage": "semantic_map_and_concept_inference",
            "task_type": "registered_source_scan",
            "task_payload": {"source_id": "source-1"},
        },
        "registered:source-1",
    )

    assert store.requeue_interrupted() == 1
    claimed = store.claim_next(worker_pid=1234)

    assert claimed["job_id"] == "interrupted"
    assert claimed["status"] == "running"
    assert claimed["stage"] == "resuming"
    assert claimed["attempt"] == 1
    assert claimed["worker_pid"] == 1234


def test_worker_reconstructs_direct_scan_credentials_outside_sqlite_payload():
    captured = {}
    app = SimpleNamespace(
        state=SimpleNamespace(
            scan_database=lambda request, **kwargs: captured.update(request=request, **kwargs)
        )
    )
    credentials = SimpleNamespace(get=lambda job_id: "vault-secret")

    runner, has_ephemeral_credential = _build_runner(
        {
            "job_id": "job-1",
            "task_type": "database_scan",
            "task_payload": {
                "host": "127.0.0.1",
                "port": 1433,
                "database": "Example",
                "username": "reader",
            },
        },
        app,
        credentials,
    )

    runner()
    assert has_ephemeral_credential is True
    assert captured["request"].password == "vault-secret"
    assert captured["request"].database == "Example"
    assert captured["resume"] is False
    assert captured["resume_concepts"] is False
    assert captured["resume_view"] is False


def test_worker_routes_registered_source_task_without_copying_password():
    captured = {}
    app = SimpleNamespace(
        state=SimpleNamespace(
            scan_registered_source=lambda **kwargs: captured.update(kwargs)
        )
    )

    runner, has_ephemeral_credential = _build_runner(
        {
            "job_id": "job-2",
            "task_type": "registered_source_scan",
            "task_payload": {
                "source_id": "source-2",
                "force_rebuild": True,
                "max_inference_batches": 3,
            },
        },
        app,
        SimpleNamespace(),
    )

    runner()
    assert has_ephemeral_credential is False
    assert captured == {
        "source_id": "source-2",
        "force_rebuild": True,
        "max_inference_batches": 3,
        "resume": False,
        "resume_concepts": False,
        "resume_view": False,
    }



def test_worker_uses_durable_stage_markers_not_attempt_number_for_resume():
    captured = {}
    app = SimpleNamespace(
        state=SimpleNamespace(
            scan_registered_source=lambda **kwargs: captured.update(kwargs)
        )
    )

    runner, has_ephemeral_credential = _build_runner(
        {
            "job_id": "job-resume",
            "attempt": 3,
            "task_type": "registered_source_scan",
            "table_profile_initialized": True,
            "concept_inference_initialized": False,
            "view_profile_initialized": True,
            "task_payload": {"source_id": "source-resume", "force_rebuild": True},
        },
        app,
        SimpleNamespace(),
    )

    runner()
    assert has_ephemeral_credential is False
    assert captured == {
        "source_id": "source-resume",
        "force_rebuild": True,
        "resume": True,
        "resume_concepts": False,
        "resume_view": True,
    }



def test_worker_rebuilds_direct_scan_from_nested_password_free_payload():
    captured = {}
    app = SimpleNamespace(
        state=SimpleNamespace(
            scan_database=lambda request, **kwargs: captured.update(
                request=request, **kwargs
            )
        )
    )
    credentials = SimpleNamespace(get=lambda job_id: "vault-secret")

    runner, has_ephemeral_credential = _build_runner(
        {
            "job_id": "job-nested",
            "attempt": 2,
            "task_type": "database_scan",
            "table_profile_initialized": True,
            "concept_inference_initialized": True,
            "view_profile_initialized": True,
            "task_payload": {
                "connection": {
                    "host": "sql.example",
                    "database": "Example",
                    "username": "reader",
                    "port": 1433,
                    "force_rebuild": True,
                }
            },
        },
        app,
        credentials,
    )

    runner()
    assert has_ephemeral_credential is True
    assert captured["request"].database == "Example"
    assert captured["request"].password == "vault-secret"
    assert captured["resume"] is True
    assert captured["resume_concepts"] is True
    assert captured["resume_view"] is True
