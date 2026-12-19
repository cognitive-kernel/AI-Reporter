from fastapi.testclient import TestClient

import app.main as main
from app.credentials import CredentialStoreError
from app.sources import SourceRegistry


class FakeCredentialStore:
    def __init__(self, fail=False):
        self.values = {}
        self.fail = fail

    def set(self, source_id, password):
        if self.fail:
            raise CredentialStoreError("vault unavailable")
        self.values[source_id] = password

    def get(self, source_id):
        return self.values.get(source_id)

    def delete(self, source_id):
        return self.values.pop(source_id, None) is not None


def setup_api(monkeypatch, tmp_path, credentials=None):
    registry = SourceRegistry(tmp_path / "knowledge.sqlite3")
    vault = credentials or FakeCredentialStore()
    monkeypatch.setattr(main, "sources", registry)
    monkeypatch.setattr(main, "source_credentials", vault)
    return TestClient(main.app), registry, vault


def source_payload(host="sql01", database="Finance", password="secret"):
    return {
        "display_name": f"{host}/{database}",
        "host": host,
        "port": 1433,
        "database": database,
        "username": "readonly",
        "password": password,
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    }


def test_source_api_creates_lists_activates_and_deletes_without_exposing_secret(
    monkeypatch, tmp_path
):
    client, registry, vault = setup_api(monkeypatch, tmp_path)

    created_response = client.post("/api/sources", json=source_payload())
    assert created_response.status_code == 201
    created = created_response.json()["source"]
    source_id = created["source_id"]
    assert "password" not in created
    assert "secret" not in created_response.text
    assert vault.get(source_id) == "secret"

    listed = client.get("/api/sources").json()
    assert listed["sources"][0]["source_id"] == source_id
    assert listed["active_source"] is None

    activated = client.post(f"/api/sources/{source_id}/activate")
    assert activated.status_code == 200
    assert activated.json()["active_source"]["source_id"] == source_id
    assert registry.get_active()["source_id"] == source_id

    deleted = client.delete(f"/api/sources/{source_id}")
    assert deleted.status_code == 200
    assert registry.get(source_id) is None
    assert vault.get(source_id) is None


def test_source_api_rolls_back_profile_when_os_vault_write_fails(
    monkeypatch, tmp_path
):
    client, registry, _ = setup_api(
        monkeypatch, tmp_path, credentials=FakeCredentialStore(fail=True)
    )

    response = client.post("/api/sources", json=source_payload())

    assert response.status_code == 503
    assert registry.list() == []


def test_source_api_rejects_missing_password_and_unknown_activation(
    monkeypatch, tmp_path
):
    client, registry, _ = setup_api(monkeypatch, tmp_path)

    payload = source_payload()
    payload.pop("password")
    assert client.post("/api/sources", json=payload).status_code == 422
    assert client.post("/api/sources/missing/activate").status_code == 404
    assert registry.list() == []


def test_source_api_does_not_delete_profile_when_vault_delete_fails(
    monkeypatch, tmp_path
):
    class FailingDeleteVault(FakeCredentialStore):
        def delete(self, source_id):
            raise CredentialStoreError("vault unavailable")

    client, registry, vault = setup_api(
        monkeypatch, tmp_path, credentials=FailingDeleteVault()
    )
    created = registry.add({
        "display_name": "sql01/Finance",
        "host": "sql01",
        "port": 1433,
        "database": "Finance",
        "username": "readonly",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    })
    response = client.delete(f"/api/sources/{created['source_id']}")

    assert response.status_code == 503
    assert registry.get(created["source_id"]) is not None
