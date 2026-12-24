from fastapi.testclient import TestClient

import app.main as main
from app.knowledge import KnowledgeStore
from app.sources import SourceRegistry


class FakeCredentialStore:
    def __init__(self):
        self.values = {}

    def set(self, source_id, password):
        self.values[source_id] = password

    def get(self, source_id):
        return self.values.get(source_id)

    def delete(self, source_id):
        return self.values.pop(source_id, None) is not None


def source_payload():
    return {
        "display_name": "sql01/Finance",
        "host": "sql01",
        "port": 1433,
        "database": "Finance",
        "username": "readonly",
        "password": "secret",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    }


class FakeConnection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeOllama:
    def health(self):
        return {"available": True, "models": [{"name": "test-model"}]}


def setup_registered_source_api(monkeypatch, tmp_path):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    vault = FakeCredentialStore()
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    monkeypatch.setattr(main, "sources", registry)
    monkeypatch.setattr(main, "source_credentials", vault)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main.app.state, "sources", registry, raising=False)
    monkeypatch.setattr(main.app.state, "source_credentials", vault, raising=False)
    client = TestClient(main.app)
    response = client.post("/api/sources", json=source_payload())
    assert response.status_code == 201
    source = response.json()["source"]
    return client, source, vault, store


def test_registered_source_scan_uses_vault_credentials_and_persists_its_identity(
    monkeypatch, tmp_path
):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    connection = FakeConnection()
    seen = {}

    def fake_connect(credentials):
        seen["credentials"] = credentials
        return connection

    monkeypatch.setattr(main, "connect", fake_connect)
    monkeypatch.setattr(main, "inspect_database", lambda conn: {
        "catalog": {"objects": [], "table_details": []},
        "coverage": {"unavailable_count": 0, "limitations": []},
        "catalog_summary": {},
        "unavailable": [],
    })
    monkeypatch.setattr(main, "validate_database_constraints", lambda *args, **kwargs: {})
    class FakeProfiler:
        VERSION = "test-profile-v1"

        def __init__(self, *args, **kwargs):
            pass

        def profile(self, conn, snapshot, **kwargs):
            return {
                "indexed_table_count": 0,
                "profiled_table_count": 0,
                "failed_table_count": 0,
                "truncated": False,
                "raw_values_disclosed": False,
                "method": "test",
            }

        def profile_views(self, connection, snapshot, **kwargs):
            return {
                "views": [],
                "view_identity_map": {},
                "profiled_view_count": 0,
                "failed_view_count": 0,
            }

    monkeypatch.setattr(main, "DataProfiler", FakeProfiler)
    import app.analysis.semantic_map as semantic_map_module
    monkeypatch.setattr(main.ollama, "health", lambda: {"available": False, "models": []})
    monkeypatch.setattr(semantic_map_module, "build_semantic_map", lambda profile, snapshot, **kwargs: {
        "business_concept_hypothesis_count": 0,
        "structural_hypothesis_count": 0,
        "data_shape_hypothesis_count": 0,
    })

    response = client.post(f"/api/sources/{source['source_id']}/scan")

    assert response.status_code == 200, response.text
    assert seen["credentials"].password == "secret"
    assert seen["credentials"].host == source["host"]
    assert response.json()["source"] == {
        "host": source["host"].casefold(),
        "port": source["port"],
        "database": source["database"],
    }
    assert store.latest_snapshot_record_for_source(response.json()["source"]) is not None
    assert connection.closed


def test_registered_source_ask_uses_its_own_snapshot_not_another_sources_latest(
    monkeypatch, tmp_path
):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    identity = {"host": source["host"].casefold(), "port": source["port"], "database": source["database"]}
    expected_id = store.save_snapshot({"source": identity, "marker": "requested"})
    store.save_snapshot({"source": {"host": "sql02", "port": 1433, "database": "Other"}, "marker": "newest"})
    connection = FakeConnection()
    monkeypatch.setattr(main, "ollama", FakeOllama())
    monkeypatch.setattr(main, "connect", lambda credentials: connection)
    seen = {}

    class FakeAssistant:
        def __init__(self, *args, **kwargs):
            seen["snapshot_id"] = kwargs["snapshot_id"]

        def answer(self, conn, question, snapshot):
            seen["snapshot"] = snapshot
            seen["question"] = question
            return {"answer": "ok"}

    monkeypatch.setattr(main, "DatabaseAssistant", FakeAssistant)
    monkeypatch.setattr(main, "_saved", lambda: {})

    response = client.post(
        f"/api/sources/{source['source_id']}/ask",
        json={"model": "test-model", "question": "test question"},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"answer": "ok"}
    assert seen["snapshot_id"] == expected_id
    assert seen["snapshot"]["marker"] == "requested"
    assert seen["question"] == "test question"
    assert connection.closed


def test_registered_source_ask_requires_a_scan_for_that_source(monkeypatch, tmp_path):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "ollama", FakeOllama())

    response = client.post(
        f"/api/sources/{source['source_id']}/ask",
        json={"model": "test-model", "question": "test question"},
    )

    assert response.status_code == 409
    assert "اسکن" in response.json()["detail"]


def test_registered_source_knowledge_returns_its_own_snapshot_and_profile(
    monkeypatch, tmp_path
):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    identity = {
        "host": source["host"].casefold(),
        "port": source["port"],
        "database": source["database"],
    }
    expected_snapshot = {
        "source": identity,
        "catalog": {"objects": [{"name": "requested-source-object"}]},
        "catalog_summary": {"object_count": 1},
        "coverage": {"unavailable_count": 0, "limitations": []},
    }
    expected_id = store.save_snapshot(expected_snapshot)
    store.save_cached_analysis(
        expected_id,
        "table_profile",
        main.DataProfiler.VERSION,
        {
            "indexed_table_count": 3,
            "profiled_table_count": 2,
            "failed_table_count": 1,
            "truncated": False,
            "method": "test-profile",
        },
    )
    store.save_snapshot({
        "source": {"host": "sql02", "port": 1433, "database": "Other"},
        "catalog": {"objects": [{"name": "other-source-object"}]},
    })

    response = client.get(f"/api/sources/{source['source_id']}/knowledge")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["snapshot_id"] == expected_id
    assert payload["source"] == identity
    assert payload["catalog"]["objects"][0]["name"] == "requested-source-object"
    assert payload["profile_summary"]["indexed_table_count"] == 3
    assert payload["profile_summary"]["profiled_table_count"] == 2


def test_registered_source_knowledge_requires_a_scan(monkeypatch, tmp_path):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)

    response = client.get(f"/api/sources/{source['source_id']}/knowledge")

    assert response.status_code == 404
    assert "اسکن" in response.json()["detail"]


def test_multi_source_report_keeps_results_and_failures_isolated(
    monkeypatch, tmp_path
):
    client, first, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    second_payload = source_payload()
    second_payload.update({
        "display_name": "sql02/Operations",
        "host": "sql02",
        "database": "Operations",
    })
    second_response = client.post("/api/sources", json=second_payload)
    assert second_response.status_code == 201
    second = second_response.json()["source"]

    first_identity = {
        "host": first["host"].casefold(),
        "port": first["port"],
        "database": first["database"],
    }
    second_identity = {
        "host": second["host"].casefold(),
        "port": second["port"],
        "database": second["database"],
    }
    store.save_snapshot({
        "source": first_identity,
        "marker": "good",
    })
    store.save_snapshot({
        "source": second_identity,
        "marker": "bad",
    })

    connections = []

    class TrackedConnection(FakeConnection):
        pass

    def fake_connect(credentials):
        connection = TrackedConnection()
        connections.append((credentials.host, connection))
        return connection

    class FakeAssistant:
        def __init__(self, *args, **kwargs):
            pass

        def answer(self, connection, question, snapshot):
            if snapshot["marker"] == "bad":
                raise main.AssistantError("insufficient evidence")
            return {"answer": "source-specific result", "data": {"rows": []}}

    monkeypatch.setattr(main, "ollama", FakeOllama())
    monkeypatch.setattr(main, "connect", fake_connect)
    monkeypatch.setattr(main, "DatabaseAssistant", FakeAssistant)
    monkeypatch.setattr(main, "_saved", lambda: {})

    response = client.post(
        "/api/reports/multi-source",
        json={
            "source_ids": [first["source_id"], second["source_id"]],
            "model": "test-model",
            "question": "compare the available records",
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["report_mode"] == "independent_source_sections"
    assert payload["successful_source_count"] == 1
    assert payload["failed_source_count"] == 1
    assert [item["status"] for item in payload["results"]] == ["success", "failed"]
    assert payload["results"][0]["result"]["answer"] == "source-specific result"
    assert payload["aggregation"]["status"] == "insufficient_sources"
    assert payload["aggregation"]["aggregation_allowed"] is False
    assert payload["aggregation"]["execution_status"] == "not_performed"
    assert len(connections) == 2
    assert all(connection.closed for _, connection in connections)


def test_multi_source_report_rejects_duplicate_source_ids(monkeypatch, tmp_path):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "ollama", FakeOllama())

    response = client.post(
        "/api/reports/multi-source",
        json={
            "source_ids": [source["source_id"], source["source_id"]],
            "model": "test-model",
            "question": "report",
        },
    )

    assert response.status_code == 400
    assert "تکراری" in response.json()["detail"]


def test_registered_source_endpoints_reject_unknown_source(monkeypatch, tmp_path):
    client, source, vault, store = setup_registered_source_api(monkeypatch, tmp_path)

    assert client.post("/api/sources/missing/scan").status_code == 404
    assert client.get("/api/sources/missing/knowledge").status_code == 404
    assert client.post(
        "/api/sources/missing/ask",
        json={"model": "test-model", "question": "test question"},
    ).status_code == 404
