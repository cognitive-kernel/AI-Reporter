from app.analysis.relationship_validator import validate_sample_value_relationships


class FakeCursor:
    def __init__(self, count=3, fail=False):
        self.count = count
        self.fail = fail
        self.calls = []
        self.timeout = None
        self.closed = False

    def execute(self, sql, params):
        if self.fail:
            raise RuntimeError("query failed")
        self.calls.append((sql, tuple(params)))

    def fetchone(self):
        return (self.count,)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.value = cursor

    def cursor(self):
        return self.value


def _evidence():
    sampled = [
        {"table_id": "T1", "schema": "s", "table": "x", "column": "A1",
         "values": {"101", "102", "103"}, "raw_values": {
             "101": 101, "102": 102, "103": 103,
         }},
        {"table_id": "T2", "schema": "s", "table": "y", "column": "B7",
         "values": {"101", "102", "103"}, "raw_values": {
             "101": 101, "102": 102, "103": 103,
         }},
    ]
    evidence = {"relationships": [{
        "from_table_id": "T1", "to_table_id": "T2",
        "from_table": {"schema": "s", "table": "x", "column": "A1"},
        "to_table": {"schema": "s", "table": "y", "column": "B7"},
        "verified": False,
    }]}
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "x"},
            {"schema_name": "s", "table_name": "y"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": "x", "column_name": "A1"},
            {"schema_name": "s", "object_name": "y", "column_name": "B7"},
        ],
    }}
    return sampled, evidence, snapshot


def test_validates_opaque_column_relationship_with_parameterized_read_only_queries():
    sampled, evidence, snapshot = _evidence()
    cursor = FakeCursor()

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is True
    assert link["confidence"] == "high"
    assert link["validation_status"] == "validated_read_only_join"
    assert result["validated_relationship_count"] == 1
    assert len(cursor.calls) == 2
    assert all("SELECT COUNT_BIG" in sql for sql, _ in cursor.calls)
    assert all("101" not in sql for sql, _ in cursor.calls)
    assert all(params == (101, 102, 103) for _, params in cursor.calls)
    assert "101" not in repr(result)
    assert cursor.timeout == 5
    assert cursor.closed is True


def test_rejects_columns_not_present_in_catalog_without_running_sql():
    sampled, evidence, snapshot = _evidence()
    snapshot["catalog"]["columns"] = snapshot["catalog"]["columns"][:1]
    cursor = FakeCursor()

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    assert result["relationships"][0]["validation_status"] == "rejected_catalog_identity"
    assert cursor.calls == []


def test_query_failure_keeps_relationship_unverified():
    sampled, evidence, snapshot = _evidence()
    cursor = FakeCursor(fail=True)

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    assert result["relationships"][0]["validation_status"] == "query_failed"
    assert result["relationships"][0]["verified"] is False
    assert result["relationships"][0]["validation_error_type"] == "RuntimeError"
