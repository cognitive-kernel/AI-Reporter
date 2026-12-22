import pytest

from app.analysis.incremental_profile import (
    IncrementalProfileMergeError,
    merge_incremental_profiles,
)


def _table(schema, name, table_id):
    return {
        "schema": schema, "table": name, "table_id": table_id,
        "columns": [], "profiling_error": False,
    }


def _link(left_id, left_name, right_id, right_name):
    return {
        "from_table_id": left_id,
        "to_table_id": right_id,
        "from_table": {"schema": "dbo", "table": left_name, "column": "id"},
        "to_table": {"schema": "dbo", "table": right_name, "column": "id"},
        "verified": True,
    }


def _previous():
    return {
        "profile_scope": "full_catalog",
        "truncated": False,
        "table_truncated": False,
        "budget_exhausted": False,
        "failed_table_count": 0,
        "profiled_table_count": 3,
        "indexed_table_count": 3,
        "total_table_count": 3,
        "tables": [
            _table("dbo", "A", "T00001"),
            _table("dbo", "B", "T00002"),
            _table("dbo", "C", "T00003"),
        ],
        "table_identity_map": {
            "T00001": {"schema": "dbo", "table": "A"},
            "T00002": {"schema": "dbo", "table": "B"},
            "T00003": {"schema": "dbo", "table": "C"},
        },
        "data_relationships": {
            "relationships": [
                _link("T00001", "A", "T00002", "B"),
                _link("T00002", "B", "T00003", "C"),
            ],
        },
        "failures": [],
    }


def test_merge_preserves_unchanged_table_ids_when_new_table_is_inserted_in_middle():
    previous = _previous()
    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": "A"},
        {"schema_name": "dbo", "table_name": "D"},
        {"schema_name": "dbo", "table_name": "B"},
        {"schema_name": "dbo", "table_name": "C"},
    ]}}
    plan = {
        "mode": "incremental",
        "new_table_keys": [("dbo", "D")],
        "changed_table_keys": [],
        "deleted_table_keys": [],
        "profile_table_keys": [("dbo", "D")],
    }
    partial = {
        "method": "profile-v2",
        "tables": [_table("dbo", "D", "T00004")],
        "data_relationships": {"relationships": []},
        "truncated": False,
        "failures": [],
    }

    merged = merge_incremental_profiles(previous, partial, plan, snapshot)

    assert [item["table_id"] for item in merged["tables"]] == [
        "T00001", "T00004", "T00002", "T00003"
    ]
    assert merged["table_identity_map"]["T00002"] == {
        "schema": "dbo", "table": "B"
    }
    assert merged["table_identity_map"]["T00003"] == {
        "schema": "dbo", "table": "C"
    }
    assert merged["profiled_table_count"] == 4
    assert len(merged["data_relationships"]["relationships"]) == 2
    assert merged["data_relationships"]["relationship_coverage"]["complete"] is False
    assert merged["incremental_sync"]["relationship_revalidation_required"] is True


def test_merge_drops_relationships_touching_refreshed_tables():
    previous = _previous()
    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": "A"},
        {"schema_name": "dbo", "table_name": "B"},
        {"schema_name": "dbo", "table_name": "C"},
    ]}}
    plan = {
        "mode": "incremental",
        "new_table_keys": [],
        "changed_table_keys": [("dbo", "B")],
        "deleted_table_keys": [],
        "profile_table_keys": [("dbo", "B")],
    }
    partial = {
        "tables": [_table("dbo", "B", "T00002")],
        "data_relationships": {"relationships": []},
        "truncated": False,
        "failures": [],
    }

    merged = merge_incremental_profiles(previous, partial, plan, snapshot)

    assert merged["data_relationships"]["relationships"] == []
    assert merged["data_relationships"]["relationship_coverage"]["missing_scope"] == "selected_to_unchanged"


def test_merge_rejects_missing_selected_table_profile():
    previous = _previous()
    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": "A"},
        {"schema_name": "dbo", "table_name": "B"},
        {"schema_name": "dbo", "table_name": "C"},
        {"schema_name": "dbo", "table_name": "D"},
    ]}}
    plan = {
        "mode": "incremental",
        "new_table_keys": [("dbo", "D")],
        "changed_table_keys": [],
        "deleted_table_keys": [],
        "profile_table_keys": [("dbo", "D")],
    }
    with pytest.raises(IncrementalProfileMergeError, match="does_not_cover"):
        merge_incremental_profiles(previous, {"tables": []}, plan, snapshot)


def test_merge_rejects_incomplete_previous_profile():
    previous = _previous()
    previous["truncated"] = True
    previous["table_truncated"] = True
    with pytest.raises(IncrementalProfileMergeError, match="previous_profile_incomplete"):
        merge_incremental_profiles(previous, {}, {"mode": "incremental"}, {})


def test_merge_accepts_optional_enrichment_truncation_when_table_coverage_is_complete():
    previous = _previous()
    previous["truncated"] = True
    previous["truncation_reasons"] = ["relationship_sample_limit"]
    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": "A"},
        {"schema_name": "dbo", "table_name": "B"},
        {"schema_name": "dbo", "table_name": "C"},
        {"schema_name": "dbo", "table_name": "D"},
    ]}}
    plan = {
        "mode": "incremental",
        "new_table_keys": [("dbo", "D")],
        "changed_table_keys": [],
        "deleted_table_keys": [],
        "profile_table_keys": [("dbo", "D")],
    }
    partial = {
        "tables": [_table("dbo", "D", "T00004")],
        "data_relationships": {"relationships": []},
        "truncated": False,
        "failures": [],
    }

    merged = merge_incremental_profiles(previous, partial, plan, snapshot)

    assert merged["profiled_table_count"] == 4
    assert merged["truncated"] is True
    assert merged["table_truncated"] is False


def test_merge_does_not_reuse_deleted_table_ids_for_new_tables():
    previous = _previous()
    snapshot = {"catalog": {"table_details": [
        {"schema_name": "dbo", "table_name": "A"},
        {"schema_name": "dbo", "table_name": "C"},
        {"schema_name": "dbo", "table_name": "D"},
    ]}}
    plan = {
        "mode": "incremental",
        "new_table_keys": [("dbo", "D")],
        "changed_table_keys": [],
        "deleted_table_keys": [("dbo", "B")],
        "profile_table_keys": [("dbo", "D")],
    }
    partial = {
        "tables": [_table("dbo", "D", "T00001")],
        "data_relationships": {"relationships": []},
        "truncated": False,
        "failures": [],
    }

    merged = merge_incremental_profiles(previous, partial, plan, snapshot)

    assert [item["table_id"] for item in merged["tables"]] == [
        "T00001", "T00003", "T00004"
    ]
