import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.knowledge import KnowledgeStore
from app.settings_store import SettingsStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", KnowledgeStore(tmp_path / "test.sqlite3"))
    return TestClient(main.app)


def test_home_serves_local_ui(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "AI-Reporter" in response.text
    assert "حافظه معنایی و اصلاح تشخیص‌ها" in response.text
    assert "saveSemanticCorrection" in response.text
    assert "loadBusinessRuleCandidates" in response.text
    assert "بررسی فرضیه‌های قواعد تجاری" in response.text
    assert "پروفایل و شناخت معنایی" in response.text
    assert "/api/database/profile" in response.text
    assert 'id="refreshAll"' in response.text
    assert 'id="loadSettings"' in response.text
    assert 'id="concept_inference_enabled"' in response.text
    assert 'id="qwen3_thinking_enabled"' in response.text
    assert 'id="ollama_temperature"' in response.text
    assert 'id="ollama_num_ctx"' in response.text
    assert 'id="ollama_max_output_tokens"' in response.text
    assert 'id="ollama_embedding_model"' in response.text
    assert 'id="concept_inference_max_batches"' in response.text
    assert "async function refreshAll()" in response.text
    assert "در حال دریافت وضعیت سیستم و Ollama" in response.text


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
    monkeypatch.setattr(main.DataProfiler, "profile", lambda self, connection, snapshot: {
        "method": main.DataProfiler.VERSION, "indexed_table_count": 0,
        "profiled_table_count": 0, "failed_table_count": 0,
        "truncated": False, "raw_values_disclosed": False, "tables": [],
    })
    import app.analysis.semantic_map as semantic_map_module
    monkeypatch.setattr(main.ollama, "health", lambda: {"available": False, "models": []})
    inference_options = {}
    def fake_semantic_map(profile, snapshot, **kwargs):
        inference_options.update(kwargs)
        return {
            "method": semantic_map_module.VERSION, "table_count": 0,
            "business_concept_hypothesis_count": 0,
            "structural_hypothesis_count": 0, "data_shape_hypothesis_count": 1,
            "data_shape_evidence": {
                "table_shape_count": 4,
                "column_role_candidate_count": 15,
                "table_role_candidate_count": 1,
            },
        }
    monkeypatch.setattr(semantic_map_module, "build_semantic_map", fake_semantic_map)
    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "not-persisted",
        "max_inference_batches": 2,
    })
    assert response.status_code == 200
    assert inference_options["max_batches"] == 2
    snapshot = main.store.latest_snapshot()
    assert snapshot["source"] == {"host": "sql01", "port": 1433, "database": "Reporting"}
    assert "password" not in snapshot
    assert snapshot["constraint_validation"]["method"] == "test"
    assert main.store.get_cached_analysis(
        response.json()["snapshot_id"], "table_profile", main.DataProfiler.VERSION
    )["method"] == main.DataProfiler.VERSION
    assert main.store.get_cached_analysis(
        response.json()["snapshot_id"], "semantic_map",
        main._semantic_map_cache_version(main.DataProfiler.VERSION)
    )["table_count"] == 0
    assert response.json()["profile_summary"]["semantic_map_version"] == (
        main._semantic_map_cache_version(main.DataProfiler.VERSION)
    )
    profile_response = client.get("/api/database/profile")
    assert profile_response.status_code == 200
    profile_summary = profile_response.json()["profile_summary"]
    assert profile_summary["indexed_table_count"] == 0
    assert profile_summary["data_shape_table_count"] == 4
    assert profile_summary["data_shape_column_role_candidate_count"] == 15
    assert profile_summary["data_shape_table_role_candidate_count"] == 1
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


def test_scan_reports_stage_for_unexpected_failure_and_logs_traceback(client, monkeypatch, caplog):
    class FakeConnection:
        closed = False
        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setattr(main, "connect", lambda credentials: connection)
    monkeypatch.setattr(
        main, "inspect_database",
        lambda conn: (_ for _ in ()).throw(RuntimeError("internal detail")),
    )

    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "test-password",
    })

    assert response.status_code == 500
    assert response.json()["detail"] == {
        "code": "database_scan_failed",
        "stage": "catalog_inspection",
        "error_type": "RuntimeError",
    }
    assert "internal detail" in caplog.text
    assert connection.closed is True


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


def test_saved_preferences_keep_password_only_in_os_credential_vault(
    client, tmp_path, monkeypatch,
):
    class FakeVault:
        password = None

        def set_password(self, service, username, password):
            self.password = password

        def get_password(self, service, username):
            return self.password

    vault = FakeVault()
    monkeypatch.setattr(main, "preferences", SettingsStore(tmp_path / "prefs.sqlite3"))
    monkeypatch.setattr(main, "_vault", lambda: vault)
    monkeypatch.setattr(main, "ollama", object())

    response = client.put("/api/settings", json={
        "host": "sql01",
        "database": "Reporting",
        "username": "reader",
        "password": "do-not-store-in-sqlite",
    })

    assert response.status_code == 200
    assert response.json()["has_password"] is True
    assert vault.password == "do-not-store-in-sqlite"
    saved = main.preferences.load()
    assert "password" not in saved
    assert "do-not-store-in-sqlite" not in repr(saved)


def test_semantic_correction_api_is_database_scoped_and_persistent(client):
    payload = {
        "host": "sql01", "port": 1433, "database": "Reporting",
        "object_type": "table", "object_key": "dbo.T041",
        "confirmed_role": "sales_header", "note": "confirmed by data owner",
    }

    saved = client.post("/api/database/semantic-memory", json=payload)

    assert saved.status_code == 200
    assert saved.json()["saved"] is True
    assert saved.json()["corrections"][0]["confirmed_role"] == "sales_header"

    loaded = client.get(
        "/api/database/semantic-memory",
        params={"host": "sql01", "port": 1433, "database": "Reporting"},
    )

    assert loaded.status_code == 200
    assert loaded.json()["corrections"][0]["object_key"] == "dbo.T041"

    isolated = client.get(
        "/api/database/semantic-memory",
        params={"host": "sql02", "port": 1433, "database": "Reporting"},
    )
    assert isolated.json()["corrections"] == []


def test_semantic_correction_api_rejects_unknown_object_type(client):
    response = client.post("/api/database/semantic-memory", json={
        "host": "sql01", "database": "Reporting",
        "object_type": "database", "object_key": "Reporting",
        "confirmed_role": "sales",
    })
    assert response.status_code == 422


def test_scan_does_not_publish_snapshot_when_profiling_fails(client, monkeypatch):
    class FakeConnection:
        closed = False
        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setattr(main, "connect", lambda credentials: connection)
    monkeypatch.setattr(main, "inspect_database", lambda conn: {
        "catalog": {"table_details": [], "columns": [], "foreign_keys": []},
        "coverage": {"unavailable_count": 0},
    })
    monkeypatch.setattr(main, "validate_database_constraints", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        main.DataProfiler, "profile",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("profile failed")),
    )

    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "test-password",
    })

    assert response.status_code == 400
    assert main.store.latest_snapshot() is None
    assert connection.closed is True


def test_business_formula_api_requires_current_catalog_and_persists_confirmed_definition(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    main.store.save_snapshot({
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
            ],
        },
    })
    payload = {
        **source, "schema_name": "dbo", "table_name": "OrderLine",
        "formula_name": "line_total",
        "expression": "[UnitPrice] * [Quantity]",
        "note": "تأییدشده توسط مالک داده",
    }

    saved = client.post("/api/database/business-formulas", json=payload)

    assert saved.status_code == 201
    assert saved.json()["saved"] is True
    assert saved.json()["formula"]["status"] == "user_confirmed"
    assert saved.json()["formula"]["referenced_columns"] == ["Quantity", "UnitPrice"]

    loaded = client.get("/api/database/business-formulas", params=source)

    assert loaded.status_code == 200
    assert len(loaded.json()["formulas"]) == 1
    assert loaded.json()["formulas"][0]["formula_name"] == "line_total"


def test_business_formula_api_rejects_columns_outside_current_catalog(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    main.store.save_snapshot({
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [{"schema_name": "dbo", "object_name": "OrderLine",
                         "column_name": "Amount", "data_type": "decimal"}],
        },
    })
    response = client.post("/api/database/business-formulas", json={
        **source, "schema_name": "dbo", "table_name": "OrderLine",
        "formula_name": "invalid", "expression": "Amount * Missing",
    })

    assert response.status_code == 422


def test_business_rule_validation_api_binds_rule_to_exact_catalog_table(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    main.store.save_snapshot({
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "IsDeleted", "data_type": "bit"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "EffectiveAt", "data_type": "datetime2"},
            ],
        },
    })
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {"op": "multiply",
                    "left": {"op": "column", "name": "UnitPrice"},
                    "right": {"op": "column", "name": "Quantity"}},
        "conditions": [{"op": "eq", "left": {"op": "column", "name": "Status"},
                        "right": "Approved"}],
        "effective_date": {"column": "EffectiveAt"},
        "status": {"column": "Status", "included_values": ["Approved"]},
        "unit": {"code": "item"},
        "currency": {"code": "USD", "conversion_policy": "none"},
        "scale": "1",
    }

    response = client.post("/api/database/business-rules/validate", json={
        **source, "definition": definition,
    })

    assert response.status_code == 200
    assert response.json()["valid"] is True
    assert response.json()["execution_ready"] is False
    assert response.json()["status"] == "validation_only"
    assert response.json()["validated_definition"]["scope"] == definition["scope"]


def test_business_rule_validation_api_rejects_table_outside_current_catalog(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    main.store.save_snapshot({
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [],
        },
    })
    response = client.post("/api/database/business-rules/validate", json={
        **source,
        "definition": {
            "dsl_version": 1,
            "scope": {"schema": "dbo", "table": "OtherTable"},
        },
    })

    assert response.status_code == 422
    assert response.json()["detail"] == "business_rule_scope_not_in_current_catalog"


def _business_rule_candidate_fixture(source):
    return {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {"op": "multiply",
                    "left": {"op": "column", "name": "UnitPrice"},
                    "right": {"op": "column", "name": "Quantity"}},
        "conditions": [{"op": "eq", "left": {"op": "column", "name": "Status"},
                        "right": "Approved"}],
        "effective_date": {"column": "EffectiveAt"},
        "status": {"column": "Status", "included_values": ["Approved"]},
        "unit": {"code": "item"},
        "currency": {"code": "USD", "conversion_policy": "none"},
        "scale": "1",
    }


def _save_business_rule_catalog_snapshot(source):
    main.store.save_snapshot({
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "int"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "EffectiveAt", "data_type": "datetime2"},
            ],
        },
    })


def test_business_rule_candidate_api_requires_explicit_approval(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    _save_business_rule_catalog_snapshot(source)
    payload = {
        **source,
        "candidate_name": "approved_line_total",
        "definition": _business_rule_candidate_fixture(source),
        "evidence": {"kind": "static_sql_projection", "review_required": True},
    }

    created = client.post("/api/database/business-rules/candidates", json=payload)
    assert created.status_code == 201
    assert created.json()["status"] == "candidate"
    assert created.json()["execution_ready"] is False

    listed = client.get("/api/database/business-rules/candidates", params=source)
    assert listed.status_code == 200
    assert len(listed.json()["candidates"]) == 1
    assert listed.json()["candidates"][0]["status"] == "candidate"

    approved = client.post(
        f"/api/database/business-rules/candidates/{created.json()['candidate_id']}/approve",
        json={**source, "approved_by": "data-owner"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["execution_ready"] is False


def test_business_rule_candidate_is_marked_stale_after_schema_change(client):
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    _save_business_rule_catalog_snapshot(source)
    created = client.post("/api/database/business-rules/candidates", json={
        **source,
        "candidate_name": "line_total",
        "definition": _business_rule_candidate_fixture(source),
    })
    assert created.status_code == 201

    changed_snapshot = {
        "source": source,
        "catalog": {
            "objects": [{"schema_name": "dbo", "name": "OrderLine"}],
            "columns": [
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Quantity", "data_type": "bigint"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "Status", "data_type": "nvarchar"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "UnitPrice", "data_type": "decimal"},
                {"schema_name": "dbo", "object_name": "OrderLine",
                 "column_name": "EffectiveAt", "data_type": "datetime2"},
            ],
        },
    }
    main.store.save_snapshot(changed_snapshot)
    approval = client.post(
        f"/api/database/business-rules/candidates/{created.json()['candidate_id']}/approve",
        json=source,
    )

    assert approval.status_code == 409
    assert approval.json()["detail"] == "business_rule_candidate_schema_changed"
    stale = main.store.get_business_rule_candidates(
        source, statuses=("stale",)
    )
    assert stale[0]["id"] == created.json()["candidate_id"]


def test_scan_candidate_discovery_persists_only_reviewable_hypotheses(tmp_path, monkeypatch):
    from app.analysis import business_rule_discovery

    store = KnowledgeStore(tmp_path / "candidate-scan.sqlite3")
    monkeypatch.setattr(main, "store", store)
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {"op": "number", "value": 1},
    }
    monkeypatch.setattr(
        business_rule_discovery, "discover_business_rule_candidates",
        lambda snapshot, profile: [{
            "candidate_name": "view_line_total",
            "definition": definition,
            "evidence": {"sources": ["visible_sql_module_ast", "current_sqlserver_catalog",
                                     "current_data_profile"]},
            "proposed_by": "automated_static_analysis",
        }],
    )

    count = main._discover_and_persist_business_rule_candidates(
        source, {"source": source, "catalog": {}}, {"tables": []}
    )

    assert count == 1
    candidates = store.get_business_rule_candidates(source)
    assert len(candidates) == 1
    assert candidates[0]["status"] == "candidate"
    assert candidates[0]["evidence"]["sources"][0] == "visible_sql_module_ast"


def test_favicon_route_serves_generated_ico(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/x-icon")
    assert response.content[:4] == b"\x00\x00\x01\x00"



def test_scan_rejects_unbounded_inference_override(client):
    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "test-password",
        "max_inference_batches": 51,
    })

    assert response.status_code == 422



def test_limited_concept_inference_reuses_persisted_profile_without_full_scan(
    client, monkeypatch,
):
    source = {"host": "sql01", "port": 1433, "database": "Reporting"}
    snapshot = {"source": source, "catalog": {"table_details": []}}
    snapshot_id = main.store.save_snapshot(snapshot)
    profile = {"method": main.DataProfiler.VERSION, "tables": [{"table_id": "T1"}]}
    main.store.save_cached_analysis(
        snapshot_id, "table_profile", main.DataProfiler.VERSION, profile
    )

    class FakeConnection:
        closed = False

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setattr(main, "connect", lambda credentials: connection)
    observed = {}

    def fake_inference(conn, cached_profile, cached_snapshot, **kwargs):
        observed["profile"] = cached_profile
        observed["snapshot"] = cached_snapshot
        observed.update(kwargs)
        return {
            "business_concept_evidence": {
                "status": "partial",
                "model": "qwen3:8b",
                "hypothesis_count": 0,
                "available_batch_count": 1847,
                "processed_batch_count": 1,
                "selection": {"full_profile_coverage": False},
            }
        }, {"status": "not_required"}

    monkeypatch.setattr(main, "_build_semantic_map_with_inference", fake_inference)
    response = client.post("/api/database/concept-inference", json={
        **source,
        "username": "reader",
        "password": "test-password",
        "max_inference_batches": 1,
    })

    assert response.status_code == 200
    assert observed["profile"] == profile
    assert observed["snapshot"] == snapshot
    assert observed["max_batches"] == 1
    assert callable(observed["progress_callback"])
    assert response.json()["inference"]["processed_batch_count"] == 1
    assert response.json()["inference"]["available_batch_count"] == 1847
    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
    cached_semantic_map = main.store.get_cached_analysis(
        snapshot_id, "semantic_map",
        f"{SEMANTIC_MAP_VERSION}:{profile['method']}",
    )
    assert cached_semantic_map is not None
    assert cached_semantic_map["business_concept_evidence"]["status"] == "partial"
    saved_index = main.store.get_database_index(source)
    assert saved_index is not None
    assert saved_index["snapshot_id"] == snapshot_id
    assert connection.closed is True


def test_limited_concept_inference_rejects_missing_saved_profile(client):
    response = client.post("/api/database/concept-inference", json={
        "host": "sql01",
        "port": 1433,
        "database": "Missing",
        "username": "reader",
        "password": "test-password",
        "max_inference_batches": 1,
    })

    assert response.status_code == 409



def test_partial_general_settings_update_preserves_legacy_database_connection(
    client, tmp_path, monkeypatch,
):
    preferences = SettingsStore(tmp_path / "prefs.sqlite3")
    preferences.save({
        "host": "192.168.1.110",
        "port": 1433,
        "database": "Rahkaran_sg3",
        "username": "AIReporter_ReadOnly",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
        "sql_query_timeout_seconds": 60,
    })
    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main, "ollama", main.ollama)
    class FakeVault:
        def get_password(self, service, username):
            return None
    monkeypatch.setattr(main, "_vault", lambda: FakeVault())
    monkeypatch.setattr(main, "OllamaClient", lambda *args, **kwargs: object())

    response = client.put("/api/settings", json={
        "model": "qwen3:8b",
        "ollama_base_url": "http://127.0.0.1:11434",
        "ollama_timeout_seconds": 600,
    })

    assert response.status_code == 200
    saved = preferences.load()
    assert saved["host"] == "192.168.1.110"
    assert saved["database"] == "Rahkaran_sg3"
    assert saved["username"] == "AIReporter_ReadOnly"
    assert saved["sql_query_timeout_seconds"] == 60
    assert saved["model"] == "qwen3:8b"
    assert saved["ollama_timeout_seconds"] == 600



def test_general_settings_expose_and_persist_model_and_inference_controls(
    client, tmp_path, monkeypatch,
):
    preferences = SettingsStore(tmp_path / "model-settings.sqlite3")
    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main, "ollama", main.ollama)
    monkeypatch.setattr(main, "OllamaClient", lambda *args, **kwargs: object())

    payload = {
        "model": "qwen3:14b",
        "ollama_base_url": "http://127.0.0.1:11434",
        "ollama_timeout_seconds": 480,
        "ollama_temperature": 0.2,
        "ollama_num_ctx": 16384,
        "ollama_max_output_tokens": 6144,
        "ollama_embedding_model": "nomic-embed-text",
        "concept_inference_enabled": False,
        "qwen3_thinking_enabled": False,
        "concept_inference_max_batches": 3,
    }
    saved = client.put("/api/settings", json=payload)
    assert saved.status_code == 200

    loaded = client.get("/api/settings")
    assert loaded.status_code == 200
    for key, value in payload.items():
        assert loaded.json()[key] == value
    assert "password" not in preferences.load()


def test_general_settings_reject_invalid_ollama_generation_parameters(client):
    response = client.put("/api/settings", json={
        "ollama_temperature": 2.5,
        "ollama_num_ctx": 1024,
    })
    assert response.status_code == 422


def test_semantic_inference_disabled_skips_model_calls_but_keeps_static_analysis(
    monkeypatch,
):
    class FakeOllama:
        def health(self):
            return {"available": True, "models": [{"name": "qwen3:8b"}]}

    captured = {}
    monkeypatch.setattr(main, "preferences", type("Prefs", (), {
        "load": staticmethod(lambda: {
            "concept_inference_enabled": False,
            "model": "qwen3:8b",
        })
    })())
    monkeypatch.setattr(main, "_ollama_client_from_preferences", lambda values: FakeOllama())
    import app.analysis.semantic_map as semantic_map_module

    def fake_build(profile, snapshot, **kwargs):
        captured.update(kwargs)
        return {
            "business_concept_evidence": {"hypothesis_count": 0},
            "data_shape_evidence": {},
        }

    monkeypatch.setattr(semantic_map_module, "build_semantic_map", fake_build)
    result, validation = main._build_semantic_map_with_inference(
        object(), {"tables": []}, {"source": {}},
    )

    assert captured["ollama"] is None
    assert captured["model"] is None
    assert result["business_concept_evidence"]["status"] == "disabled"
    assert result["business_concept_evidence"]["inference_status"] == "disabled"
    assert validation["status"] == "not_required"

def test_home_ui_separates_registered_database_connections_from_general_settings(client):
    response = client.get("/")

    assert response.status_code == 200
    assert "تنظیمات عمومی مدل و تحلیل" in response.text
    assert "اتصال هر پایگاه داده و رمز آن فقط در بخش" in response.text
    assert 'id="sourceDetails"' in response.text
    assert 'id="host"' not in response.text
    assert 'id="password"' not in response.text



def test_registered_source_knowledge_returns_data_shape_metrics_and_evidence(
    client, tmp_path, monkeypatch,
):
    from app.analysis.semantic_map import VERSION as SEMANTIC_MAP_VERSION
    from app.sources import SourceRegistry

    registry = SourceRegistry(tmp_path / "sources.sqlite3")
    created = registry.add({
        "display_name": "Opaque benchmark",
        "host": "sql01",
        "port": 1433,
        "database": "OpaqueLab",
        "username": "reader",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    })
    monkeypatch.setattr(main, "sources", registry)
    source = {"host": "sql01", "port": 1433, "database": "OpaqueLab"}
    snapshot_id = main.store.save_snapshot({
        "source": source, "catalog": {"table_details": []},
    })
    profile = {
        "method": main.DataProfiler.VERSION,
        "indexed_table_count": 4,
        "profiled_table_count": 4,
        "tables": [],
    }
    semantic_map = {
        "method": SEMANTIC_MAP_VERSION,
        "data_shape_hypothesis_count": 1,
        "data_shape_evidence": {
            "table_shape_count": 4,
            "column_role_candidate_count": 15,
            "table_role_candidate_count": 1,
        },
        "data_relationship_evidence": {
            "relationships": [{"verified": True}],
        },
        "business_concept_evidence": {"hypotheses": []},
    }
    main.store.save_cached_analysis(
        snapshot_id, "table_profile", main.DataProfiler.VERSION, profile,
    )
    main.store.save_cached_analysis(
        snapshot_id, "semantic_map",
        f"{SEMANTIC_MAP_VERSION}:{main.DataProfiler.VERSION}", semantic_map,
    )

    response = client.get(
        f"/api/sources/{created['source_id']}/knowledge"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["profile_summary"]["data_shape_table_count"] == 4
    assert body["profile_summary"]["data_shape_column_role_candidate_count"] == 15
    assert body["profile_summary"]["data_shape_table_role_candidate_count"] == 1
    assert body["data_shape_evidence"]["table_shape_count"] == 4
    assert body["data_relationship_evidence"]["relationships"][0]["verified"] is True
