import pytest

from app.knowledge.store import KnowledgeStore


def test_incremental_sync_state_round_trips_database_and_table_versions(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    tables = [
        {
            "schema_name": "dbo",
            "table_name": "Orders",
            "object_id": 42,
            "min_valid_version": 7,
        },
        {
            "schema_name": "sales",
            "table_name": "OrderLines",
            "object_id": 84,
            "min_valid_version": 9,
        },
    ]

    assert store.get_incremental_sync_state(source) is None
    store.save_incremental_sync_state(source, 15, "a" * 64, tables)

    state = store.get_incremental_sync_state(source)
    assert state["current_version"] == 15
    assert state["catalog_fingerprint"] == "a" * 64
    assert state["tables"] == tables
    assert state["updated_at"]


def test_incremental_sync_state_is_scoped_to_exact_database_identity(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")
    source = {"host": "sql01", "port": 1433, "database": "Warehouse"}
    other = {"host": "sql02", "port": 1433, "database": "Warehouse"}

    store.save_incremental_sync_state(source, 15, "a" * 64, [])

    assert store.get_incremental_sync_state(other) is None


@pytest.mark.parametrize("version,tables", [
    (-1, []),
    (5, [{"schema_name": "dbo", "table_name": "T", "object_id": 1,
          "min_valid_version": 6}]),
    (5, [{"schema_name": "dbo", "table_name": "T", "object_id": 0,
          "min_valid_version": 1}]),
    (5, [
        {"schema_name": "dbo", "table_name": "T", "object_id": 1,
         "min_valid_version": 1},
        {"schema_name": "DBO", "table_name": "t", "object_id": 2,
         "min_valid_version": 1},
    ]),
])
def test_incremental_sync_state_rejects_invalid_or_ambiguous_metadata(
    tmp_path, version, tables,
):
    store = KnowledgeStore(tmp_path / "knowledge.sqlite3")

    with pytest.raises(ValueError):
        store.save_incremental_sync_state(
            {"host": "sql01", "port": 1433, "database": "Warehouse"},
            version,
            "a" * 64,
            tables,
        )
