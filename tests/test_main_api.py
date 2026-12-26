import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.knowledge import KnowledgeStore
from app.settings_store import SettingsStore
from app.credentials import CredentialStoreError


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
    assert "بارگذاری ایندکس محلی / اسکن اولیه" in response.text
    assert '/static/js/app.js' in response.text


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
    monkeypatch.setattr(main.DataProfiler, "profile", lambda self, connection, snapshot, **kwargs: {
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
            "structural_hypothesis_count": 0, "data_shape_hypothesis_count": 0,
        }
    monkeypatch.setattr(semantic_map_module, "build_semantic_map", fake_semantic_map)
    response = client.post("/api/database/scan", json={
        "host": "sql01", "port": 1433, "database": "Reporting",
        "username": "reader", "password": "not-persisted",
        "max_inference_batches": 2,
    })
    assert response.status_code == 200
    assert inference_options["defer_inference"] is True
    assert "max_batches" not in inference_options
    snapshot = main.store.latest_snapshot()
    assert snapshot["source"] == {"host": "sql01", "port": 1433, "database": "Reporting"}
    assert "password" not in snapshot
    assert snapshot["constraint_validation"]["method"] == "test"
    assert main.store.get_cached_analysis(
        response.json()["snapshot_id"], "table_profile", main.DataProfiler.VERSION
    )["method"] == main.DataProfiler.VERSION
    assert main.store.get_cached_analysis(
        response.json()["snapshot_id"], "semantic_map",
        f"{semantic_map_module.VERSION}:{main.DataProfiler.VERSION}"
    )["table_count"] == 0
    assert response.json()["profile_summary"]["semantic_map_version"] == (
        f"{semantic_map_module.VERSION}:{main.DataProfiler.VERSION}"
    )
    profile_response = client.get("/api/database/profile")
    assert profile_response.status_code == 200
    assert profile_response.json()["profile_summary"]["indexed_table_count"] == 0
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
    assert "test-password" not in response.text
    assert "test-password" not in caplog.text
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
    class FakeCredentialStore:
        password = None

        def set(self, source_id, password):
            self.password = password

        def get(self, source_id):
            return self.password

        def delete(self, source_id):
            self.password = None
            return True

    credentials = FakeCredentialStore()
    preferences = SettingsStore(tmp_path / "prefs.sqlite3")
    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main.app.state, "preferences", preferences)
    monkeypatch.setattr(main.app.state, "default_credentials", credentials)
    monkeypatch.setattr(main.app.state, "update_ollama", lambda *args: None)

    response = client.put("/api/settings", json={
        "host": "sql01",
        "database": "Reporting",
        "username": "reader",
        "password": "do-not-store-in-sqlite",
    })

    assert response.status_code == 200
    assert response.json()["has_password"] is True
    assert "do-not-store-in-sqlite" not in response.text
    assert credentials.password == "do-not-store-in-sqlite"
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


def test_static_assets_are_separate_and_served(client):
    page = client.get("/")
    css = client.get("/static/css/app.css")
    js = client.get("/static/js/app.js")
    api_js = client.get("/static/js/api.js")
    scan_js = client.get("/static/js/scan_jobs.js")
    state_js = client.get("/static/js/state.js")
    assert page.status_code == 200
    assert '/static/css/app.css' in page.text
    assert '/static/js/app.js' in page.text
    assert 'type="module"' in page.text
    assert '<style>' not in page.text
    assert '<script>' not in page.text
    assert css.status_code == 200
    assert js.status_code == 200
    assert api_js.status_code == 200
    assert scan_js.status_code == 200
    assert state_js.status_code == 200
    assert "export { $, api, credentials, settingsPayload, loadSettings }" in api_js.text


def test_remote_api_requires_bearer_token(client, monkeypatch):
    monkeypatch.setattr(main.settings, "app_host", "0.0.0.0")
    monkeypatch.setattr(main.settings, "app_api_token", "x" * 32)
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": "Bearer invalid"}).status_code == 401
    accepted = client.get(
        "/api/metrics", headers={"Authorization": "Bearer " + "x" * 32}
    )
    assert accepted.status_code == 200


def test_service_mode_requires_auth_even_behind_loopback_proxy(client, monkeypatch):
    monkeypatch.setattr(main.settings, "app_host", "127.0.0.1")
    monkeypatch.setattr(main.settings, "app_auth_required", True)
    monkeypatch.setattr(main.settings, "app_api_token", "p" * 32)
    assert client.get("/api/metrics").status_code == 401
    assert client.get(
        "/api/metrics", headers={"Authorization": "Bearer " + "p" * 32}
    ).status_code == 200


def test_https_mode_rejects_plaintext_api_requests(client, monkeypatch):
    monkeypatch.setattr(main.settings, "app_host", "127.0.0.1")
    monkeypatch.setattr(main.settings, "app_auth_required", True)
    monkeypatch.setattr(main.settings, "app_require_https", True)
    monkeypatch.setattr(main.settings, "app_api_token", "t" * 32)
    response = client.get(
        "/api/metrics", headers={"Authorization": "Bearer " + "t" * 32}
    )
    assert response.status_code == 403
    assert client.get("/").status_code == 403


def test_api_requires_valid_bearer_token_in_service_mode(client, monkeypatch):
    monkeypatch.setattr(main.settings, "app_auth_required", True)
    monkeypatch.setattr(main.settings, "app_api_token", "a" * 40)

    missing = client.get("/api/metrics")
    invalid = client.get("/api/metrics", headers={"Authorization": "Bearer wrong-token"})
    valid = client.get("/api/metrics", headers={"Authorization": "Bearer " + "a" * 40})

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert valid.status_code == 200
    assert missing.headers["www-authenticate"] == "Bearer"
    assert missing.json()["request_id"]


def test_api_rate_limit_applies_before_endpoint_execution(client, monkeypatch):
    main._api_rate_windows.clear()
    monkeypatch.setattr(main.settings, "app_rate_limit_per_minute", 10)
    responses = [client.get("/api/metrics") for _ in range(11)]
    assert all(response.status_code == 200 for response in responses[:10])
    assert responses[10].status_code == 429
    assert responses[10].headers["retry-after"] == "60"

def test_domain_errors_are_mapped_at_http_boundary(client):
    response = client.get("/api/sources/not-registered/knowledge")
    assert response.status_code == 404
    assert response.json()["error_type"] == "DomainError"
    assert response.json()["request_id"]


def test_modular_ui_entrypoint_and_required_assets_are_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert '/static/css/app.css' in response.text
    assert '/static/js/app.js' in response.text

    for asset in (
        "/static/css/app.css",
        "/static/js/app.js",
        "/static/js/api.js",
        "/static/js/scan_jobs.js",
        "/static/js/state.js",
    ):
        asset_response = client.get(asset)
        assert asset_response.status_code == 200
        assert asset_response.content

def test_get_settings_keeps_saved_connection_visible_when_credential_vault_is_unavailable(
    client, tmp_path, monkeypatch,
):
    preferences = SettingsStore(tmp_path / "saved.sqlite3")
    preferences.save({
        "host": "sql01",
        "port": 1433,
        "database": "Reporting",
        "username": "reader",
        "driver": "ODBC Driver 18 for SQL Server",
        "encrypt": True,
        "trust_server_certificate": False,
    })

    class UnavailableCredentialStore:
        def get(self, _account):
            raise CredentialStoreError("credential backend unavailable")

    monkeypatch.setattr(main, "preferences", preferences)
    monkeypatch.setattr(main.app.state, "preferences", preferences, raising=False)
    monkeypatch.setattr(
        main.app.state, "default_credentials", UnavailableCredentialStore(), raising=False
    )

    response = client.get("/api/settings")

    assert response.status_code == 200
    assert response.json()["host"] == "sql01"
    assert response.json()["database"] == "Reporting"
    assert response.json()["username"] == "reader"
    assert response.json()["has_password"] is None
    assert response.json()["credential_store_available"] is False
    assert "password" not in response.json() or response.json()["password"] == ""

    monkeypatch.setattr(main.app.state, "update_ollama", lambda *args: None, raising=False)
    saved_response = client.put("/api/settings", json={
        "host": "sql02",
        "database": "ReportingNext",
        "username": "reader",
        "password": None,
    })
    assert saved_response.status_code == 200
    assert saved_response.json()["saved"] is True
    assert saved_response.json()["has_password"] is None
    assert saved_response.json()["credential_store_available"] is False
    assert preferences.load()["host"] == "sql02"
