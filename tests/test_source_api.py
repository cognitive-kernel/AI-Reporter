from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.main as main
from app.credentials import CredentialStoreError
from app.sources import SourceRegistry
from app.settings_store import SettingsStore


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
    database_path = tmp_path / "knowledge.sqlite3"
    registry = SourceRegistry(database_path)
    preferences = SettingsStore(database_path)
    vault = credentials or FakeCredentialStore()
    default_credentials = FakeCredentialStore()
    monkeypatch.setattr(main, "sources", registry)
    monkeypatch.setattr(main, "source_credentials", vault)
    monkeypatch.setattr(main.app.state, "sources", registry, raising=False)
    monkeypatch.setattr(main.app.state, "source_credentials", vault, raising=False)
    monkeypatch.setattr(main.app.state, "preferences", preferences, raising=False)
    monkeypatch.setattr(main.app.state, "default_credentials", default_credentials, raising=False)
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



def _configure_multi_source_api(monkeypatch, tmp_path, results_by_host):
    client, registry, _ = setup_api(monkeypatch, tmp_path)
    profiles = [
        registry.add({
            "display_name": "North",
            "host": "sql01",
            "port": 1433,
            "database": "North",
            "username": "readonly",
            "driver": "ODBC Driver 18 for SQL Server",
            "encrypt": True,
            "trust_server_certificate": False,
        }),
        registry.add({
            "display_name": "South",
            "host": "sql02",
            "port": 1433,
            "database": "South",
            "username": "readonly",
            "driver": "ODBC Driver 18 for SQL Server",
            "encrypt": True,
            "trust_server_certificate": False,
        }),
    ]

    class FakeStore:
        def latest_snapshot_record_for_source(self, source):
            snapshot_id = 11 if source["host"] == "sql01" else 22
            return {
                "id": snapshot_id,
                "snapshot": {"source": source, "catalog": {}},
            }

    class FakeConnection:
        def __init__(self, host):
            self.host = host
            self.closed = False

        def close(self):
            self.closed = True

    class FakeAssistant:
        def __init__(self, client, model, **kwargs):
            self.snapshot_id = kwargs["snapshot_id"]

        def answer(self, connection, question, snapshot):
            return results_by_host[connection.host]

    monkeypatch.setattr(main, "store", FakeStore())
    monkeypatch.setattr(
        main,
        "_registered_source_credentials",
        lambda source_id: (
            registry.get(source_id),
            SimpleNamespace(host=registry.get(source_id)["host"]),
        ),
    )
    monkeypatch.setattr(
        main,
        "connect",
        lambda credentials: FakeConnection(credentials.host),
    )
    monkeypatch.setattr(main, "_saved", lambda: {})
    monkeypatch.setattr(
        main.ollama,
        "health",
        lambda: {"available": True, "models": [{"name": "local-model"}]},
    )
    monkeypatch.setattr(main, "DatabaseAssistant", FakeAssistant)
    return client, [item["source_id"] for item in profiles]


def _aggregate_result(month_column, measure_column, values, host, database, snapshot_id):
    sql = (
        f"SELECT [{month_column}] AS [{month_column}], "
        f"SUM([Amount]) AS [{measure_column}] FROM [dbo].[Rows] "
        f"GROUP BY [{month_column}]"
    )
    columns = [month_column, measure_column]
    return {
        "answer": "source result",
        "sql": sql,
        "data": {
            "columns": columns,
            "rows": [
                {month_column: month, measure_column: amount}
                for month, amount in values
            ],
            "row_count": len(values),
            "truncated": False,
        },
        "provenance": {
            "source": {"host": host, "port": 1433, "database": database},
            "snapshot_id": snapshot_id,
            "sql": sql,
            "execution": {
                "row_count": len(values), "truncated": False,
                "returned_columns": columns,
            },
        },
        "semantic_dictionary": {
            "unit": {"value": "unknown", "validated": False}
        },
    }


def _api_aggregation_contract(source_ids):
    return {
        "measure_label": "Net amount",
        "disjoint_sources_confirmed": True,
        "disjointness_note": "Each database contains a separate geographic partition.",
        "source_mappings": [
            {
                "source_id": source_ids[0],
                "measure_column": "Total",
                "dimension_columns": {"month": "Month"},
                "unit": "currency_amount",
                "currency": "USD",
                "scale": "1",
                "time_grain": "month",
                "measure_grain": "invoice_line",
                "confirmation_note": "Confirmed against the North source.",
            },
            {
                "source_id": source_ids[1],
                "measure_column": "SumValue",
                "dimension_columns": {"month": "Period"},
                "unit": "currency_amount",
                "currency": "USD",
                "scale": "1",
                "time_grain": "month",
                "measure_grain": "invoice_line",
                "confirmation_note": "Confirmed against the South source.",
            },
        ],
    }


def test_multi_source_api_runs_each_database_and_returns_confirmed_aggregate(
    monkeypatch, tmp_path
):
    from decimal import Decimal

    results = {
        "sql01": _aggregate_result(
            "Month", "Total",
            [("2026-01", Decimal("100")), ("2026-02", Decimal("25"))],
            "sql01", "North", 11,
        ),
        "sql02": _aggregate_result(
            "Period", "SumValue",
            [("2026-01", Decimal("50")), ("2026-03", Decimal("40"))],
            "sql02", "South", 22,
        ),
    }
    client, source_ids = _configure_multi_source_api(
        monkeypatch, tmp_path, results
    )

    response = client.post("/api/reports/multi-source", json={
        "source_ids": source_ids,
        "model": "local-model",
        "question": "مجموع مبلغ به تفکیک ماه",
        "aggregation_contract": _api_aggregation_contract(source_ids),
    })

    assert response.status_code == 200
    report = response.json()
    assert report["report_mode"] == "confirmed_cross_source_aggregate"
    assert report["successful_source_count"] == 2
    assert report["aggregation"]["status"] == "aggregated"
    assert report["aggregation"]["total"] == "215"
    assert report["aggregation"]["row_count"] == 3
    assert report["aggregation"]["rows"][0]["source_count"] == 2
    assert len(report["aggregation"]["source_summaries"]) == 2
    assert report["results"][0]["result"]["aggregation_candidates"]["sum_aliases"] == ["Total"]
    assert report["results"][0]["result"]["aggregation_candidates"]["dimension_aliases"] == ["Month"]
    assert report["results"][1]["result"]["aggregation_candidates"]["sum_aliases"] == ["SumValue"]
    assert len(report["results"]) == 2


def test_multi_source_api_without_contract_keeps_results_separate(
    monkeypatch, tmp_path
):
    results = {
        "sql01": _aggregate_result("Month", "Total", [("2026-01", 100)], "sql01", "North", 11),
        "sql02": _aggregate_result("Period", "SumValue", [("2026-01", 50)], "sql02", "South", 22),
    }
    for result in results.values():
        result["semantic_dictionary"] = {
            field: {"value": value, "validated": True}
            for field, value in {
                "unit": "currency_amount",
                "currency": "USD",
                "scale": "1",
                "time_grain": "month",
                "measure_grain": "invoice_line",
            }.items()
        }
    client, source_ids = _configure_multi_source_api(
        monkeypatch, tmp_path, results
    )

    response = client.post("/api/reports/multi-source", json={
        "source_ids": source_ids,
        "model": "local-model",
        "question": "مجموع مبلغ",
    })

    assert response.status_code == 200
    report = response.json()
    assert report["report_mode"] == "independent_source_sections"
    assert report["aggregation"]["status"] == "requires_contract"
    assert report["aggregation"]["aggregation_allowed"] is False
    assert report["aggregation"]["execution_status"] == "not_performed"
    assert report["aggregation"]["candidate_semantic_reconciliation"]["status"] == "compatible"
    assert len(report["results"]) == 2


def test_multi_source_api_rejects_repeated_source_ids(monkeypatch, tmp_path):
    client, source_ids = _configure_multi_source_api(
        monkeypatch,
        tmp_path,
        {
            "sql01": _aggregate_result("Month", "Total", [], "sql01", "North", 11),
            "sql02": _aggregate_result("Period", "SumValue", [], "sql02", "South", 22),
        },
    )

    response = client.post("/api/reports/multi-source", json={
        "source_ids": [source_ids[0], source_ids[0]],
        "model": "local-model",
        "question": "مجموع مبلغ",
    })

    assert response.status_code == 400
