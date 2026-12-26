import app.main as main
import app.sqlserver.incremental_sync as incremental_sync


def _profile():
    return {
        "profile_scope": "full_catalog",
        "truncated": False,
        "failed_table_count": 0,
        "profiled_table_count": 2,
        "total_table_count": 2,
        "indexed_table_count": 2,
        "tables": [
            {"table_id": "T00001", "schema": "dbo", "table": "A",
             "columns": [], "profiling_error": False},
            {"table_id": "T00002", "schema": "dbo", "table": "B",
             "columns": [], "profiling_error": False},
        ],
        "table_identity_map": {
            "T00001": {"schema": "dbo", "table": "A"},
            "T00002": {"schema": "dbo", "table": "B"},
        },
        "data_relationships": {"relationships": []},
        "failures": [],
    }


def _snapshot():
    return {
        "catalog": {
            "table_details": [
                {"schema_name": "dbo", "table_name": "A"},
                {"schema_name": "dbo", "table_name": "B"},
            ],
        },
    }


def test_incremental_profile_falls_back_to_full_without_checkpoint(monkeypatch):
    cleared_stages = []

    class FakeStore:
        def get_database_index(self, _source):
            return None

        def get_incremental_sync_state(self, _source):
            return None

        def clear_analysis_checkpoints(self, _source, stage):
            cleared_stages.append(stage)

    full = {"tables": [{"schema": "dbo", "table": "A"}]}
    monkeypatch.setattr(main, "store", FakeStore())
    monkeypatch.setattr(main, "_profile_database", lambda *_args, **_kwargs: full)

    result, plan = main._profile_database_incrementally(
        object(), _snapshot(), {"host": "sql01", "database": "db"},
    )

    assert result is full
    assert plan == {
        "mode": "full",
        "reason": "incremental_checkpoint_or_index_missing",
    }
    assert cleared_stages == ["deep_profile_table", "table_profile", "concept_inference_batch"]


def test_incremental_profile_profiles_only_planned_tables(monkeypatch):
    source = {"host": "sql01", "database": "db"}
    previous = _profile()
    previous_snapshot = _snapshot()
    snapshot = _snapshot()
    plan = {
        "mode": "incremental",
        "profile_table_keys": [("dbo", "B")],
        "new_table_keys": [],
        "changed_table_keys": [("dbo", "B")],
        "deleted_table_keys": [],
    }

    invalidations = []

    class FakeStore:
        def get_database_index(self, _source):
            return {"snapshot_id": 7, "profile": previous}

        def get_incremental_sync_state(self, _source):
            return {"current_version": 10, "tables": []}

        def get_snapshot_record(self, _snapshot_id):
            return {"snapshot": previous_snapshot}

        def clear_analysis_checkpoint_units(self, source, stage, unit_keys):
            invalidations.append({
                "source": source, "stage": stage, "unit_keys": unit_keys,
            })

        def clear_analysis_checkpoints(self, source, stage):
            invalidations.append({
                "source": source, "stage": stage, "unit_keys": "all",
            })

        def get_analysis_checkpoint(self, *_args, **_kwargs):
            return None

        def save_analysis_checkpoint(self, *_args, **_kwargs):
            pass

        def prune_analysis_checkpoints(self, *_args, **_kwargs):
            return 0

    monkeypatch.setattr(main, "store", FakeStore())
    monkeypatch.setattr(incremental_sync, "tracking_state", lambda _snapshot: {
        "current_version": 12, "tracked_table_count": 2, "user_table_count": 2,
    })
    monkeypatch.setattr(incremental_sync, "tracking_tables", lambda _snapshot: {
        ("dbo", "A"): {"schema_name": "dbo", "table_name": "A", "object_id": 1,
                       "min_valid_version": 1},
        ("dbo", "B"): {"schema_name": "dbo", "table_name": "B", "object_id": 2,
                       "min_valid_version": 1},
    })
    monkeypatch.setattr(incremental_sync, "detect_changed_table_ids",
                        lambda *_args, **_kwargs: {2})
    monkeypatch.setattr(incremental_sync, "build_incremental_plan",
                        lambda *_args, **_kwargs: plan)

    calls = []
    partial = {
        "tables": [{
            "table_id": "T00002", "schema": "dbo", "table": "B",
            "columns": [], "profiling_error": False,
        }],
        "data_relationships": {"relationships": []},
        "failed_table_count": 0,
        "table_truncated": False,
        "budget_exhausted": False,
        "truncated": False,
        "failures": [],
    }

    def fake_profile(_connection, _snapshot, table_keys=None):
        calls.append(table_keys)
        return partial

    monkeypatch.setattr(main, "_profile_database", fake_profile)

    result, returned_plan = main._profile_database_incrementally(
        object(), snapshot, source,
    )

    assert calls == [[("dbo", "B")]]
    assert [item["stage"] for item in invalidations] == [
        "deep_profile_table", "table_profile", "concept_inference_batch",
    ]
    assert invalidations[0]["unit_keys"] == ['["dbo","b"]']
    assert invalidations[1]["unit_keys"] == ['["dbo","b"]']
    batch_keys = invalidations[2]["unit_keys"]
    assert "batch-000000" in batch_keys
    assert all(key.startswith("batch-000000") for key in batch_keys)
    assert returned_plan is plan
    assert [item["table"] for item in result["tables"]] == ["A", "B"]
    assert result["incremental_sync"]["changed_table_count"] == 1
    assert result["data_relationships"]["relationship_coverage"]["complete"] is False


def test_incremental_checkpoint_published_from_complete_tracking_snapshot(monkeypatch):
    captured = {}

    class FakeStore:
        def save_incremental_sync_state(
            self, source, current_version, catalog_fingerprint, table_states,
        ):
            captured.update({
                "source": source,
                "current_version": current_version,
                "catalog_fingerprint": catalog_fingerprint,
                "table_states": table_states,
            })

    snapshot = {
        "catalog": {
            "change_tracking": [{
                "current_version": 25,
                "tracked_table_count": 1,
                "user_table_count": 1,
            }],
            "change_tracking_tables": [{
                "schema_name": "dbo",
                "table_name": "Orders",
                "object_id": 10,
                "min_valid_version": 1,
            }],
        },
        "unavailable": [],
    }
    source = {"host": "sql01", "database": "db"}
    monkeypatch.setattr(main, "store", FakeStore())

    assert main._save_incremental_sync_checkpoint(source, snapshot) is True
    assert captured["current_version"] == 25
    assert captured["table_states"][0]["object_id"] == 10
    assert captured["catalog_fingerprint"] == main._catalog_fingerprint(snapshot)
