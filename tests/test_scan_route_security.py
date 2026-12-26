import json
from types import SimpleNamespace

from app.contracts.requests import ConnectionRequest
from app.routes import scan as scan_routes


def test_scan_job_payload_excludes_password_and_uses_secret_store(monkeypatch):
    captured = {}

    class FakeJobStore:
        @staticmethod
        def find_active(_source_key):
            return None

    class FakeSecretStore:
        @staticmethod
        def get(_key):
            return None

    class FakeScanJobs:
        store = FakeJobStore()

        @staticmethod
        def start_task(task_type, task_payload, source_key, **kwargs):
            captured.update(
                task_type=task_type,
                task_payload=task_payload,
                source_key=source_key,
                **kwargs,
            )
            return {"job_id": "job-1", "status": "queued", "reused": False}

    monkeypatch.setattr(scan_routes, "ensure_scan_worker", lambda: None)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        scan_jobs=FakeScanJobs(),
        default_credentials=FakeSecretStore(),
    )))
    payload = ConnectionRequest(
        host="sql.example",
        database="Finance",
        username="readonly",
        password="sensitive-password",
    )

    result = scan_routes.start_database_scan_job(payload, request)

    assert result["job_id"] == "job-1"
    assert captured["task_type"] == "database_scan"
    assert "password" not in captured["task_payload"]["connection"]
    assert "sensitive-password" not in json.dumps(captured["task_payload"])
    assert captured["secret"] == "sensitive-password"
    assert captured["secret_store"] is request.app.state.default_credentials
