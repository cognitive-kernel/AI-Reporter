from app.knowledge import KnowledgeStore


def test_snapshot_round_trip(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot = {"catalog": {"tables": [{"name": "Orders"}]}}
    store.save_snapshot(snapshot)
    assert store.latest_snapshot() == snapshot


def test_empty_store(tmp_path):
    assert KnowledgeStore(tmp_path / "empty.sqlite3").latest_snapshot() is None


def test_analysis_cache_round_trip_and_key_isolation(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "sales"}, "catalog": {}})
    profile = {"profiled_table_count": 12, "candidates": [{"table_id": "T00001"}]}
    store.save_cached_analysis(snapshot_id, "table_profile", "all_tables", profile)

    assert store.get_cached_analysis(snapshot_id, "table_profile", "all_tables") == profile
    assert store.get_cached_analysis(snapshot_id, "semantic_discovery", "all_tables") is None


def test_latest_cached_analysis_reads_payload_across_version_keys(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "sales"}})
    older = {"method": "profile-v1", "profiled_table_count": 4}
    newer = {"method": "profile-v2", "profiled_table_count": 7}

    store.save_cached_analysis(snapshot_id, "table_profile", "profile-v1", older)
    store.save_cached_analysis(snapshot_id, "table_profile", "profile-v2", newer)

    assert store.get_latest_cached_analysis(snapshot_id, "table_profile") == newer
    assert store.get_latest_cached_analysis(snapshot_id, "semantic_map") is None


def test_new_scan_preserves_previous_snapshot_and_its_cache(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "db", "port": 1433, "database": "sales"}
    old_id = store.save_snapshot({"source": source, "catalog": {"version": 1}})
    store.save_cached_analysis(old_id, "table_profile", "all_tables", {"version": 1})

    new_id = store.save_snapshot({"source": source, "catalog": {"version": 2}})

    assert store.latest_snapshot_record() == {
        "id": new_id, "snapshot": {"source": source, "catalog": {"version": 2}}
    }
    assert store.get_cached_analysis(old_id, "table_profile", "all_tables") == {"version": 1}
    assert store.get_snapshot_record(old_id)["snapshot"] == {
        "source": source, "catalog": {"version": 1}
    }
    assert store.get_cached_analysis(new_id, "table_profile", "all_tables") is None
    assert store.latest_snapshot() == {"source": source, "catalog": {"version": 2}}


def test_snapshots_for_different_databases_are_not_replaced(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    first = store.save_snapshot({"source": {"host": "db1"}, "catalog": {}})
    second = store.save_snapshot({"source": {"host": "db2"}, "catalog": {}})

    assert first != second
    assert store.latest_snapshot()["source"]["host"] == "db2"


def test_semantic_corrections_are_database_scoped_and_latest_wins(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    first_db = {"host": "sql01", "port": 1433, "database": "Reporting"}
    other_db = {"host": "sql02", "port": 1433, "database": "Reporting"}

    first_id = store.save_semantic_correction(
        first_db, "table", "dbo.T041", "sales_header", "confirmed by review"
    )
    second_id = store.save_semantic_correction(
        first_db, "table", "dbo.T041", "purchase_header", "corrected role"
    )
    store.save_semantic_correction(
        other_db, "table", "dbo.T041", "inventory_header"
    )

    corrections = store.get_semantic_corrections(first_db)

    assert len(corrections) == 1
    assert corrections[0]["id"] == second_id
    assert corrections[0]["confirmed_role"] == "purchase_header"
    assert corrections[0]["note"] == "corrected role"
    assert first_id < second_id
    assert store.get_semantic_corrections(other_db)[0]["confirmed_role"] == "inventory_header"


def test_semantic_corrections_reject_invalid_objects_and_empty_roles(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Reporting"}

    import pytest
    with pytest.raises(ValueError, match="Unsupported"):
        store.save_semantic_correction(source, "database", "dbo.T1", "sales")
    with pytest.raises(ValueError, match="Confirmed role"):
        store.save_semantic_correction(source, "table", "dbo.T1", "")


def test_semantic_memory_preserves_case_sensitive_database_identity(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    upper = {"host": "sql01", "port": 1433, "database": "Sales"}
    lower = {"host": "sql01", "port": 1433, "database": "sales"}

    store.save_semantic_correction(upper, "table", "dbo.T1", "sales_header")

    assert store.get_semantic_corrections(lower) == []



def test_latest_snapshot_is_selected_independently_for_each_database(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    first_source = {"host": "SQL01", "port": 1433, "database": "Finance"}
    second_source = {"host": "sql02", "port": 1433, "database": "Finance"}
    first_id = store.save_snapshot({"source": first_source, "catalog": {"version": 1}})
    store.save_snapshot({"source": second_source, "catalog": {"version": 2}})
    newest_first_id = store.save_snapshot(
        {"source": {"host": "sql01", "port": 1433, "database": "Finance"},
         "catalog": {"version": 3}}
    )

    record = store.latest_snapshot_record_for_source(first_source)

    assert record["id"] == newest_first_id
    assert record["id"] != first_id
    assert record["snapshot"]["catalog"]["version"] == 3
    assert store.latest_snapshot_record_for_source(second_source)["snapshot"]["catalog"] == {
        "version": 2
    }


def test_latest_snapshot_for_source_does_not_match_another_database_or_case(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    store.save_snapshot({
        "source": {"host": "sql01", "port": 1433, "database": "Finance"},
        "catalog": {},
    })

    assert store.latest_snapshot_record_for_source({
        "host": "sql01", "port": 1433, "database": "finance"
    }) is None
    assert store.latest_snapshot_record_for_source({
        "host": "sql02", "port": 1433, "database": "Finance"
    }) is None


def test_business_formulas_are_versioned_and_scoped_to_catalog_fingerprint(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    first = store.save_business_formula(
        source, "a" * 64, "dbo", "OrderLine", "line_total",
        "[UnitPrice] * [Quantity]", ["UnitPrice", "Quantity"],
        note="Confirmed by the finance owner",
    )
    second = store.save_business_formula(
        source, "a" * 64, "dbo", "OrderLine", "line_total",
        "[UnitPrice] * [Quantity]", ["UnitPrice", "Quantity"],
        note="Reconfirmed",
    )

    current = store.get_business_formulas(source, "a" * 64)
    stale = store.get_business_formulas(source, "b" * 64)

    assert first < second
    assert len(current) == 1
    assert current[0]["version"] == 2
    assert current[0]["status"] == "user_confirmed"
    assert current[0]["referenced_columns"] == ["Quantity", "UnitPrice"]
    assert stale == []


def test_business_formula_memory_is_isolated_by_database_identity(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    first = {"host": "sql01", "port": 1433, "database": "Sales"}
    second = {"host": "sql02", "port": 1433, "database": "Sales"}
    store.save_business_formula(
        first, "a" * 64, "dbo", "OrderLine", "line_total",
        "[UnitPrice] * [Quantity]", ["UnitPrice", "Quantity"],
    )

    assert store.get_business_formulas(second, "a" * 64) == []


def test_business_rule_candidates_are_versioned_database_scoped_and_pending_approval(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {"op": "number", "value": 1},
    }
    evidence = {"source": "static_sql_analysis", "confidence": "candidate"}
    first = store.save_business_rule_candidate(
        source, "a" * 64, definition, evidence, "line_total",
    )
    repeated = store.save_business_rule_candidate(
        source, "a" * 64, definition, evidence, "line_total",
    )
    changed_definition = {
        **definition, "measure": {"op": "number", "value": 2},
    }
    second = store.save_business_rule_candidate(
        source, "a" * 64, changed_definition, evidence, "line_total",
    )

    candidates = store.get_business_rule_candidates(source, "a" * 64)
    assert repeated == first
    assert first < second
    assert len(candidates) == 1
    assert candidates[0]["id"] == second
    assert candidates[0]["version"] == 2
    assert candidates[0]["status"] == "candidate"
    assert candidates[0]["approved_by"] == ""
    assert store.get_business_rule_candidates(
        {"host": "sql02", "port": 1433, "database": "Sales"}, "a" * 64
    ) == []
    assert store.get_business_rule_candidates(source, "b" * 64) == []


def test_business_rule_candidate_approval_requires_current_fingerprint_and_pending_state(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    candidate_id = store.save_business_rule_candidate(
        source, "a" * 64,
        {"scope": {"schema": "dbo", "table": "OrderLine"}},
        {"review": "required"},
    )

    assert not store.set_business_rule_candidate_status(
        source, candidate_id, "b" * 64, "approved", "data-owner"
    )
    assert store.set_business_rule_candidate_status(
        source, candidate_id, "a" * 64, "approved", "data-owner"
    )
    assert not store.set_business_rule_candidate_status(
        source, candidate_id, "a" * 64, "rejected", "data-owner"
    )
    approved = store.get_business_rule_candidates(
        source, "a" * 64, statuses=("approved",)
    )
    assert len(approved) == 1
    assert approved[0]["approved_by"] == "data-owner"


def test_pending_business_rule_candidates_are_automatically_staled_on_schema_change(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Sales"}
    definition = {"scope": {"schema": "dbo", "table": "OrderLine"}}
    candidate_id = store.save_business_rule_candidate(source, "a" * 64, definition)
    approved_id = store.save_business_rule_candidate(
        source, "a" * 64, definition, candidate_name="approved_rule"
    )
    assert store.set_business_rule_candidate_status(
        source, approved_id, "a" * 64, "approved", "data-owner"
    )
    changed = store.mark_stale_business_rule_candidates(source, "b" * 64)

    assert changed == 2
    stale = store.get_business_rule_candidates(source, statuses=("stale",))
    assert {item["id"] for item in stale} == {candidate_id, approved_id}
    assert all(item["status"] == "stale" for item in stale)
    assert store.mark_stale_business_rule_candidates(source, "b" * 64) == 0



def test_oversized_analysis_cache_is_skipped_without_failing(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "large"}})
    store.MAX_CACHED_ANALYSIS_BYTES = 32

    saved = store.save_cached_analysis(
        snapshot_id, "semantic_map", "large_catalog", {"payload": "x" * 100}
    )

    assert saved is False
    assert store.get_cached_analysis(snapshot_id, "semantic_map", "large_catalog") is None


def test_analysis_cache_within_limit_is_saved(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "small"}})
    store.MAX_CACHED_ANALYSIS_BYTES = 1024
    payload = {"tables": [{"id": "T1"}]}

    saved = store.save_cached_analysis(snapshot_id, "semantic_map", "small_catalog", payload)

    assert saved is True
    assert store.get_cached_analysis(snapshot_id, "semantic_map", "small_catalog") == payload



def test_oversized_table_profile_is_still_saved(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "large"}})
    store.MAX_CACHED_ANALYSIS_BYTES = 32
    payload = {"profile": "x" * 100}

    saved = store.save_cached_analysis(snapshot_id, "table_profile", "all_tables", payload)

    assert saved is True
    assert store.get_cached_analysis(snapshot_id, "table_profile", "all_tables") == payload


def test_oversized_semantic_map_is_skipped(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    snapshot_id = store.save_snapshot({"source": {"host": "db", "database": "large"}})
    store.MAX_CACHED_ANALYSIS_BYTES = 32

    saved = store.save_cached_analysis(
        snapshot_id, "semantic_map", "large_catalog", {"payload": "x" * 100}
    )

    assert saved is False
    assert store.get_cached_analysis(snapshot_id, "semantic_map", "large_catalog") is None



def test_large_snapshot_and_cache_payloads_are_compressed_and_round_trip(tmp_path):
    import sqlite3

    path = tmp_path / "knowledge.sqlite3"
    store = KnowledgeStore(path)
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    payload = {
        "tables": [
            {
                "schema": "dbo",
                "name": f"Table{index}",
                "columns": [
                    {
                        "name": f"Column{column}",
                        "description": "repeated structural metadata " * 12,
                    }
                    for column in range(20)
                ],
            }
            for index in range(500)
        ]
    }
    snapshot = {"source": source, "catalog": payload}
    snapshot_id = store.save_snapshot(snapshot)
    assert store.save_cached_analysis(snapshot_id, "table_profile", "v1", payload)

    with sqlite3.connect(path) as db:
        snapshot_raw = db.execute(
            "SELECT payload FROM snapshots WHERE id=?", (snapshot_id,)
        ).fetchone()[0]
        cache_raw = db.execute(
            "SELECT payload FROM analysis_cache WHERE snapshot_id=?", (snapshot_id,)
        ).fetchone()[0]

    assert snapshot_raw.startswith(store.PAYLOAD_COMPRESSION_PREFIX)
    assert cache_raw.startswith(store.PAYLOAD_COMPRESSION_PREFIX)
    assert len(snapshot_raw) < len(store._json(snapshot))
    assert len(cache_raw) < len(store._json(payload))
    assert store.get_snapshot_record(snapshot_id)["snapshot"] == snapshot
    assert store.get_cached_analysis(snapshot_id, "table_profile", "v1") == payload


def test_legacy_plain_json_payloads_remain_readable(tmp_path):
    import sqlite3

    path = tmp_path / "knowledge.sqlite3"
    store = KnowledgeStore(path)
    snapshot = {"source": {"host": "db", "database": "legacy"}, "catalog": {"version": 1}}
    snapshot_id = store.save_snapshot(snapshot)

    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE snapshots SET payload=? WHERE id=?",
            (store._json(snapshot), snapshot_id),
        )

    assert store.get_snapshot_record(snapshot_id)["snapshot"] == snapshot


def test_analysis_checkpoint_pruning_removes_deleted_and_no_longer_eligible_units(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    store.save_analysis_checkpoint(source, "deep_profile_table", "dbo.A", "a" * 64, {"ok": 1})
    store.save_analysis_checkpoint(source, "deep_profile_table", "dbo.B", "b" * 64, {"ok": 2})
    store.save_analysis_checkpoint(source, "deep_profile_queue", "queue", "c" * 64, {
        "candidate_table_keys": ["dbo.A", "dbo.B"],
        "pending_table_keys": [],
    })

    removed = store.prune_analysis_checkpoints(
        source, "deep_profile_table", ["dbo.A"]
    )

    assert removed == 1
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", "dbo.A", "a" * 64
    ) == {"ok": 1}
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", "dbo.B", "b" * 64
    ) is None
    assert store.get_analysis_checkpoint(
        source, "deep_profile_queue", "queue", "c" * 64
    )["candidate_table_keys"] == ["dbo.A", "dbo.B"]


def test_analysis_checkpoint_units_can_be_invalidated_for_changed_tables(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    store.save_analysis_checkpoint(source, "deep_profile_table", "dbo.Changed", "a" * 64, {"old": True})
    store.save_analysis_checkpoint(source, "deep_profile_table", "dbo.Stable", "b" * 64, {"old": True})

    removed = store.clear_analysis_checkpoint_units(
        source, "deep_profile_table", ["dbo.Changed"]
    )

    assert removed == 1
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", "dbo.Changed", "a" * 64
    ) is None
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", "dbo.Stable", "b" * 64
    ) == {"old": True}


def test_checkpoint_pruning_handles_catalogs_larger_than_sqlite_bind_limit(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "LargeWarehouse"}
    keys = [f"dbo.T{index:05d}" for index in range(1200)]
    store.save_analysis_checkpoint(
        source, "deep_profile_table", "seed", "0" * 64, {"index": -1}
    )
    database_key = store._database_key(source)
    with store._connect() as db:
        db.executemany(
            "INSERT INTO analysis_checkpoints(database_key,stage,unit_key,fingerprint,"
            "payload,status,updated_at) VALUES(?,?,?,?,?,'completed','test')",
            [
                (database_key, "deep_profile_table", key, f"{index:064x}",
                 store._json({"index": index}))
                for index, key in enumerate(keys)
            ],
        )

    removed = store.prune_analysis_checkpoints(
        source, "deep_profile_table", ["seed", *keys[:1100]]
    )

    assert removed == 100
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", keys[0], f"{0:064x}"
    ) == {"index": 0}
    assert store.get_analysis_checkpoint(
        source, "deep_profile_table", keys[-1], f"{1199:064x}"
    ) is None
