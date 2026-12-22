import pytest

from app.sqlserver.incremental_sync import (
    _catalog_fingerprint,
    build_incremental_plan,
    detect_changed_table_ids,
    quote_identifier,
    table_metadata_fingerprints,
)


def _snapshot(version=20, tables=None, changed_tracking=True):
    tables = tables or [
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "min_valid_version": 1},
    ]
    catalog_tables = [
        {"schema_name": item["schema_name"], "table_name": item["table_name"],
         "object_id": item["object_id"], "temporal_type_desc": "NON_TEMPORAL_TABLE"}
        for item in tables
    ]
    columns = [
        {"schema_name": item["schema_name"], "object_name": item["table_name"],
         "column_name": "Id", "data_type": "int", "is_nullable": False}
        for item in tables
    ]
    catalog = {
        "table_details": catalog_tables,
        "columns": columns,
        "primary_keys": [],
        "unique_constraints": [],
        "check_constraints": [],
        "default_constraints": [],
        "indexes": [],
        "foreign_keys": [],
        "change_tracking": ([{
            "current_version": version,
            "tracked_table_count": len(tables),
            "user_table_count": len(tables),
            "auto_cleanup": True,
        }] if changed_tracking else []),
        "change_tracking_tables": tables,
    }
    return {"catalog": catalog}


def _profile(count=2):
    return {
        "profile_scope": "full_catalog",
        "truncated": False,
        "failed_table_count": 0,
        "profiled_table_count": count,
        "indexed_table_count": count,
        "total_table_count": count,
        "table_truncated": False,
        "budget_exhausted": False,
        "tables": [],
    }


def _state(tables=None, version=20):
    tables = tables or [
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "min_valid_version": 1},
    ]
    return {
        "current_version": version,
        "catalog_fingerprint": _catalog_fingerprint(
            _snapshot(version=version, tables=tables)
        ),
        "tables": tables,
    }


def test_quote_identifier_escapes_closing_bracket_and_rejects_control_chars():
    assert quote_identifier("sales]archive") == "[sales]]archive]"
    with pytest.raises(ValueError):
        quote_identifier("dbo\nT")


def test_detect_changed_table_ids_uses_bounded_union_and_bound_versions():
    class Cursor:
        def __init__(self):
            self.calls = []
        def execute(self, sql, params):
            self.calls.append((sql, params))
        def fetchall(self):
            return [(10,)]
        def close(self):
            pass

    class Connection:
        timeout = 30
        def __init__(self):
            self.instance = Cursor()
        def cursor(self):
            return self.instance

    connection = Connection()
    tracked = {
        ("dbo", f"T{i}"): {
            "schema_name": "dbo", "table_name": f"T{i}", "object_id": i,
        }
        for i in range(1, 6)
    }
    changed = detect_changed_table_ids(
        connection, tracked, previous_version=7, batch_size=2, timeout=4,
    )

    assert changed == {10}
    assert len(connection.instance.calls) == 3
    assert all(len(params) <= 2 and set(params) == {7}
               for _, params in connection.instance.calls)
    assert all("CHANGETABLE(CHANGES [dbo]." in sql
               for sql, _ in connection.instance.calls)
    assert connection.timeout == 30


def test_table_metadata_fingerprint_changes_when_column_definition_changes():
    before = _snapshot()
    after = _snapshot()
    after["catalog"]["columns"][0]["data_type"] = "bigint"

    old = table_metadata_fingerprints(before)
    new = table_metadata_fingerprints(after)
    assert old[("dbo", "orders")] != new[("dbo", "orders")]
    assert old[("dbo", "customers")] == new[("dbo", "customers")]


def test_incremental_plan_separates_changed_new_deleted_and_unchanged_tables():
    previous_tables = [
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Obsolete", "object_id": 40,
         "min_valid_version": 1},
    ]
    previous = _snapshot(tables=previous_tables)
    current_tables = [
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "min_valid_version": 1},
        {"schema_name": "sales", "table_name": "Invoices", "object_id": 30,
         "min_valid_version": 11},
    ]
    current = _snapshot(version=25, tables=current_tables)
    current["catalog"]["table_details"] = [
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "temporal_type_desc": "NON_TEMPORAL_TABLE"},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "temporal_type_desc": "NON_TEMPORAL_TABLE"},
        {"schema_name": "sales", "table_name": "Invoices", "object_id": 30,
         "temporal_type_desc": "NON_TEMPORAL_TABLE"},
    ]
    current["catalog"]["columns"].append({
        "schema_name": "sales", "object_name": "Invoices",
        "column_name": "Id", "data_type": "int", "is_nullable": False,
    })
    state = _state(tables=[
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
         "min_valid_version": 1},
        {"schema_name": "dbo", "table_name": "Obsolete", "object_id": 40,
         "min_valid_version": 1},
    ])
    plan = build_incremental_plan(
        current, previous, state, _profile(count=3), changed_object_ids={10},
    )

    assert plan["mode"] == "incremental"
    assert plan["profile_table_keys"] == [("dbo", "Orders"), ("sales", "Invoices")]
    assert plan["new_table_keys"] == [("sales", "invoices")]
    assert plan["deleted_table_keys"] == [("dbo", "obsolete")]
    assert plan["changed_table_keys"] == [("dbo", "orders")]
    assert plan["unchanged_table_keys"] == [("dbo", "customers")]
    assert plan["relationships_must_be_rebuilt"] is True


@pytest.mark.parametrize("reason,current,state,profile", [
    ("change_tracking_unavailable_or_incomplete", _snapshot(changed_tracking=False),
     _state(), _profile()),
    ("checkpoint_missing", _snapshot(), None, _profile()),
    ("previous_profile_incomplete", _snapshot(), _state(),
     {**_profile(), "table_truncated": True, "truncated": True}),
    ("change_tracking_checkpoint_expired",
     _snapshot(version=10, tables=[
         {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
          "min_valid_version": 12},
         {"schema_name": "dbo", "table_name": "Customers", "object_id": 20,
          "min_valid_version": 1},
     ]), _state(version=10), _profile()),
])
def test_incremental_planner_fails_closed_to_full_scan(reason, current, state, profile):
    previous_version = state["current_version"] if state else 20
    previous = _snapshot(version=previous_version)
    plan = build_incremental_plan(current, previous, state, profile, set())
    assert plan == {"mode": "full", "reason": reason}



def test_approximate_row_count_does_not_invalidate_table_metadata_fingerprint():
    before = _snapshot()
    after = _snapshot()
    before["catalog"]["table_details"][0]["approximate_row_count"] = 100
    after["catalog"]["table_details"][0]["approximate_row_count"] = 120
    assert table_metadata_fingerprints(before) == table_metadata_fingerprints(after)


def test_planner_rejects_checkpoint_not_matching_previous_snapshot_version():
    previous = _snapshot(version=9)
    state = _state(version=10)
    state["catalog_fingerprint"] = _catalog_fingerprint(previous)
    plan = build_incremental_plan(
        _snapshot(version=20), previous, state, _profile(), set(),
    )
    assert plan == {"mode": "full", "reason": "checkpoint_snapshot_version_mismatch"}


def test_planner_rejects_checkpoint_table_identity_mismatch():
    previous = _snapshot()
    state = _state(tables=[
        {"schema_name": "dbo", "table_name": "Orders", "object_id": 10,
         "min_valid_version": 1},
    ])
    state["catalog_fingerprint"] = _catalog_fingerprint(previous)
    plan = build_incremental_plan(
        _snapshot(), previous, state, _profile(), set(),
    )
    assert plan == {"mode": "full", "reason": "checkpoint_snapshot_table_mismatch"}


def test_metadata_only_change_marks_table_for_reprofiling():
    previous = _snapshot()
    current = _snapshot()
    current["catalog"]["columns"][0]["is_nullable"] = True
    plan = build_incremental_plan(
        current, previous, _state(), _profile(), set(),
    )
    assert plan["mode"] == "incremental"
    assert plan["profile_table_keys"] == [("dbo", "Orders")]


def test_module_or_trigger_changes_force_full_refresh():
    previous = _snapshot()
    current = _snapshot()
    previous["module_analysis"] = {"modules": [{"name": "vOrders", "parse_status": "parsed"}]}
    current["module_analysis"] = {"modules": [{"name": "vOrders", "parse_status": "failed"}]}
    plan = build_incremental_plan(
        current, previous, _state(), _profile(), set(),
    )
    assert plan == {"mode": "full", "reason": "database_module_metadata_changed"}


def test_planner_rejects_checkpoint_catalog_fingerprint_mismatch():
    previous = _snapshot()
    state = _state()
    state["catalog_fingerprint"] = "0" * 64
    plan = build_incremental_plan(
        _snapshot(version=20), previous, state, _profile(), set(),
    )
    assert plan == {
        "mode": "full",
        "reason": "checkpoint_catalog_fingerprint_mismatch",
    }


def test_planner_fails_closed_when_change_tracking_metadata_is_unavailable():
    current = _snapshot(version=20)
    current["unavailable"] = ["change_tracking_tables"]
    plan = build_incremental_plan(
        current, _snapshot(), _state(), _profile(), set(),
    )
    assert plan == {
        "mode": "full",
        "reason": "change_tracking_unavailable_or_incomplete",
    }


def test_planner_allows_optional_enrichment_truncation_with_full_table_coverage():
    previous = _snapshot()
    profile = {
        **_profile(),
        "truncated": True,
        "truncation_reasons": ["relationship_sample_limit", "deep_profile_limit_or_failure"],
    }
    plan = build_incremental_plan(
        _snapshot(version=21), previous, _state(), profile, set(),
    )
    assert plan["mode"] == "incremental"
