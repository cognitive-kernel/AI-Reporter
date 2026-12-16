import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.knowledge import KnowledgeStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", KnowledgeStore(tmp_path / "test.sqlite3"))
    return TestClient(main.app)


def test_home_serves_local_ui(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "AI-Reporter" in response.text


def test_knowledge_requires_a_completed_scan(client):
    response = client.get("/api/database/knowledge")
    assert response.status_code == 404


def test_scan_stores_only_database_identity_and_metadata(client, monkeypatch):
    class FakeConnection:
        closed = False
        def close(self):
            self.closed = True

    fake = FakeConnection()
    monkeypatch.setattr(main, "connect", lambda credentials: fake)
    monkeypatch.setattr(main, "inspect_database", lambda connection: {
        "catalog": {"objects": [{"name": "Orders"}]},
        "coverage": {"unavailable_count": 0}
    })
    monkeypatch.setattr(main, "validate_database_constraints", lambda connection, snapshot, timeout: {
        "method": "test", "results": [], "raw_values_disclosed": False
    })
    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "not-persisted"
    })
    assert response.status_code == 200
    snapshot = main.store.latest_snapshot()
    assert snapshot["source"] == {"host": "sql01", "port": 1433, "database": "Reporting"}
    assert "password" not in snapshot
    assert snapshot["constraint_validation"]["method"] == "test"
    assert fake.closed is True


def test_question_rejects_snapshot_for_another_database(client):
    main.store.save_snapshot({"source": {
        "host": "sql01", "port": 1433, "database": "Reporting"
    }, "catalog": {}})
    response = client.post("/api/assistant/ask", json={
        "host": "sql02", "port": 1433, "database": "Other",
        "username": "reader", "password": "secret",
        "model": "installed-model", "question": "تعداد سفارش‌ها"
    })
    assert response.status_code == 409


def test_question_rejects_uninstalled_model(client, monkeypatch):
    main.store.save_snapshot({"source": {
        "host": "sql01", "port": 1433, "database": "Reporting"
    }, "catalog": {}})
    monkeypatch.setattr(main.ollama, "health", lambda: {
        "available": True, "models": [{"name": "known-model"}]
    })
    response = client.post("/api/assistant/ask", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "secret",
        "model": "missing-model", "question": "تعداد سفارش‌ها"
    })
    assert response.status_code == 400



def test_scan_returns_bad_request_when_sql_connection_fails(client, monkeypatch):
    monkeypatch.setattr(
        main, "connect",
        lambda credentials: (_ for _ in ()).throw(main.SqlServerError("connection failed"))
    )
    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "test-password"
    })
    assert response.status_code == 400
    assert response.json()["detail"] == "connection failed"
