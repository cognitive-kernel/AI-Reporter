from app.analysis.relationship_validator import validate_sample_value_relationships


class FakeCursor:
    def __init__(self, counts=None, fail=False):
        self.counts = list(counts or [3, 3, (3, 3, 3, 1, 1)])
        self.fail = fail
        self.calls = []
        self.closed = False

    def execute(self, sql, params):
        if self.fail:
            raise RuntimeError("query failed")
        self.calls.append((sql, tuple(params)))

    def fetchone(self):
        value = self.counts.pop(0)
        return value if isinstance(value, tuple) else (value,)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.value = cursor
        self.timeout = None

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
        "from_table": {"schema": "s", "table": "x", "column": "A1", "data_type": "int", "distinct_count": 3, "distinct_ratio": 1.0},
        "to_table": {"schema": "s", "table": "y", "column": "B7", "data_type": "int", "distinct_count": 3, "distinct_ratio": 1.0},
        "evidence_type": "sampled_value_overlap",
        "shared_distinct_value_count": 3,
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


def test_validates_opaque_column_relationship_against_all_sampled_values():
    sampled, evidence, snapshot = _evidence()
    cursor = FakeCursor()

    connection = FakeConnection(cursor)
    result = validate_sample_value_relationships(
        connection, sampled, evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is False
    assert link["sample_validation_passed"] is True
    assert link["validation_scope"] == "sampled_values_only"
    assert link["validation_status"] == "sample_validated_read_only_join"
    assert link["validation"]["left_to_right_sample_coverage"] == 1.0
    assert link["validation"]["right_to_left_sample_coverage"] == 1.0
    assert result["sample_validated_relationship_count"] == 1
    assert result["validated_relationship_count"] == 0
    assert link["validation"]["join_cardinality"] == {
        "matched_row_pairs": 3,
        "source_distinct_values": 3,
        "target_distinct_values": 3,
        "max_target_rows_per_value": 1,
        "max_source_rows_per_value": 1,
    }
    assert link["validation"]["target_row_multiplication_detected"] is False
    assert len(cursor.calls) == 3
    assert all("SELECT COUNT_BIG" in sql for sql, _ in cursor.calls)
    assert all("101" not in sql for sql, _ in cursor.calls)
    assert cursor.calls[0][1] == (101, 102, 103)
    assert cursor.calls[1][1] == (101, 102, 103)
    assert cursor.calls[2][1] == (101, 102, 103, 101, 102, 103, 101, 102, 103)
    assert "101" not in repr(result)
    assert connection.timeout == 5
    assert cursor.closed is True


def test_detects_orphaned_values_in_one_direction():
    sampled, evidence, snapshot = _evidence()
    sampled[0]["values"].add("104")
    sampled[0]["raw_values"]["104"] = 104
    cursor = FakeCursor(counts=[3, 3, (3, 3, 3, 1, 1)])

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is False
    assert link["validation_status"] == "probable_only_live_join_not_confirmed"
    assert link["validation"]["left_to_right_sample_coverage"] == 0.75
    assert link["validation"]["left_to_right_orphan_count"] == 1
    assert link["confidence_assessment"]["contradiction_count"] == 1
    assert link["confidence"] != "high"
    assert cursor.calls[0][1] == (101, 102, 103, 104)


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


def test_high_fanout_join_match_remains_ambiguous_and_unverified():
    sampled, evidence, snapshot = _evidence()
    evidence["relationships"][0]["max_shared_value_fanout"] = 3
    cursor = FakeCursor()

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["validation_status"] == "ambiguous_shared_value_fanout"
    assert link["verified"] is False
    assert link["confidence"] == "low"
    assert link["confidence_assessment"]["contradiction_count"] == 1
    assert result["validated_relationship_count"] == 0



def test_reports_target_side_row_multiplication_for_sampled_join_values():
    sampled, evidence, snapshot = _evidence()
    cursor = FakeCursor(counts=[3, 3, (7, 3, 3, 4, 1)])

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is False
    assert link["sample_validation_passed"] is True
    assert link["validation"]["target_row_multiplication_detected"] is True
    assert link["validation"]["sampled_join_shape"] == "one_to_many"
    assert link["validation"]["join_cardinality"]["matched_row_pairs"] == 7
    assert link["validation"]["join_cardinality"]["max_target_rows_per_value"] == 4
    assert link["validation"]["join_cardinality"]["max_source_rows_per_value"] == 1
    assert link["validation"]["cardinality_scope"] == "sampled_source_values_only"
    assert len(cursor.calls) == 3
    assert all("SELECT COUNT_BIG" in sql for sql, _ in cursor.calls)
    assert cursor.calls[2][1] == (
        101, 102, 103, 101, 102, 103, 101, 102, 103
    )
    assert "101" not in repr(result)



def test_reports_source_side_row_multiplication_for_sampled_join_values():
    sampled, evidence, snapshot = _evidence()
    cursor = FakeCursor(counts=[3, 3, (7, 3, 3, 1, 4)])

    result = validate_sample_value_relationships(
        FakeConnection(cursor), sampled, evidence, snapshot,
    )

    validation = result["relationships"][0]["validation"]
    assert validation["target_row_multiplication_detected"] is False
    assert validation["source_row_multiplication_detected"] is True
    assert validation["sampled_join_shape"] == "many_to_one"
    assert validation["join_cardinality"]["max_source_rows_per_value"] == 4


def test_builds_live_validation_candidates_from_local_static_sql_join_lineage():
    from app.analysis.relationship_validator import build_static_sql_join_hypotheses

    module_analysis = {"modules": [{
        "schema": "dbo", "name": "vw_opaque", "parse_status": "parsed",
        "join_evidence": [{
            "join_type": "INNER", "select_id": "select:1",
            "equality_pairs": [{
                "left": {"source_schema": "s", "source_name": "x", "column": "A1"},
                "right": {"source_schema": "s", "source_name": "y", "column": "B7"},
            }],
        }],
    }]}
    identities = {
        "T1": {"schema": "s", "table": "x"},
        "T2": {"schema": "s", "table": "y"},
    }
    sampled = [
        {"table_id": "T1", "schema": "s", "table": "x", "column": "A1", "data_type": "int",
         "values": {"101", "102", "103"}},
        {"table_id": "T2", "schema": "s", "table": "y", "column": "B7", "data_type": "bigint",
         "values": {"101", "102", "103"}},
        {"table_id": "T3", "schema": "s", "table": "z", "column": "C9",
         "values": {"101", "102", "103"}},
    ]

    result = build_static_sql_join_hypotheses(module_analysis, identities, sampled)

    assert len(result) == 1
    assert result[0]["max_shared_value_fanout"] == 3
    assert result[0]["evidence_type"] == "static_sql_join"
    assert result[0]["validation_status"] == "static_sql_join_pending_live_validation"
    assert result[0]["from_table_id"] == "T1"
    assert result[0]["to_table_id"] == "T2"
    assert result[0]["static_sql_join_evidence"]["module_name"] == "vw_opaque"


def test_static_sql_join_candidate_builder_rejects_external_database_and_missing_samples():
    from app.analysis.relationship_validator import build_static_sql_join_hypotheses

    module_analysis = {"modules": [{
        "parse_status": "parsed", "join_evidence": [{"equality_pairs": [
            {"left": {"source_schema": "s", "source_name": "x", "column": "A1",
                      "source_database": "ExternalDb"},
             "right": {"source_schema": "s", "source_name": "y", "column": "B7"}},
            {"left": {"source_schema": "s", "source_name": "x", "column": "A1"},
             "right": {"source_schema": "s", "source_name": "y", "column": "Missing"}},
        ]}],
    }]}
    identities = {"T1": {"schema": "s", "table": "x"},
                  "T2": {"schema": "s", "table": "y"}}
    sampled = [{"table_id": "T1", "schema": "s", "table": "x", "column": "A1"},
               {"table_id": "T2", "schema": "s", "table": "y", "column": "B7"}]

    assert build_static_sql_join_hypotheses(module_analysis, identities, sampled) == []



def test_full_table_validation_promotes_complete_subset_relationship():
    from app.analysis.relationship_validator import validate_full_table_relationships

    sampled, evidence, snapshot = _evidence()
    evidence["relationships"][0].update({
        "from_table": {"schema": "s", "table": "x", "column": "A1"},
        "to_table": {"schema": "s", "table": "y", "column": "B7"},
        "validation_status": "sample_validated_read_only_join",
        "sample_validation_passed": True,
    })
    cursor = FakeCursor(counts=[(6, 3, 6, 0, 3, 2, 1, 6)])
    connection = FakeConnection(cursor)

    result = validate_full_table_relationships(connection, evidence, snapshot)

    link = result["relationships"][0]
    assert link["verified"] is True
    assert link["full_table_verified"] is True
    assert link["validation_scope"] == "full_table"
    assert link["validation_status"] == "validated_full_scope_read_only_join"
    assert link["full_table_validation"]["left_to_right_distinct_coverage"] == 1.0
    assert link["full_table_validation"]["right_to_left_distinct_coverage"] == 0.5
    assert result["full_table_validated_relationship_count"] == 1
    assert len(cursor.calls) == 1
    sql, params = cursor.calls[0]
    assert "FULL OUTER JOIN" in sql
    assert "GROUP BY" in sql
    assert params == ()
    assert "101" not in repr(result)
    assert connection.timeout == 5
    assert cursor.closed is True


def test_full_table_validation_does_not_promote_partial_or_many_to_many_links():
    from app.analysis.relationship_validator import validate_full_table_relationships

    _, evidence, snapshot = _evidence()
    evidence["relationships"][0].update({
        "validation_status": "sample_validated_read_only_join",
        "from_table": {"schema": "s", "table": "x", "column": "A1"},
        "to_table": {"schema": "s", "table": "y", "column": "B7"},
    })
    cursor = FakeCursor(counts=[(5, 3, 3, 1, 1, 4, 3, 2)])

    result = validate_full_table_relationships(
        FakeConnection(cursor), evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is False
    assert link["full_table_verified"] is False
    assert link["full_table_validation_status"] == "many_to_many_ambiguous"
    assert result["full_table_validated_relationship_count"] == 0


def test_full_table_validation_fails_closed_on_query_error_and_skips_unvalidated():
    from app.analysis.relationship_validator import validate_full_table_relationships

    _, evidence, snapshot = _evidence()
    evidence["relationships"][0].update({
        "validation_status": "sample_validated_read_only_join",
        "from_table": {"schema": "s", "table": "x", "column": "A1"},
        "to_table": {"schema": "s", "table": "y", "column": "B7"},
    })
    cursor = FakeCursor(fail=True)

    result = validate_full_table_relationships(
        FakeConnection(cursor), evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["verified"] is False
    assert link["full_table_validation_status"] == "query_failed"
    assert link["full_table_validation_error_type"] == "RuntimeError"
    assert cursor.closed is True

    evidence["relationships"][0]["validation_status"] = "probable_only_live_join_not_confirmed"
    untouched = FakeCursor()
    result = validate_full_table_relationships(
        FakeConnection(untouched), evidence, snapshot,
    )
    assert untouched.calls == []
    assert result["full_table_validation_attempted_count"] == 0



def test_full_table_validation_uses_static_sql_lineage_to_resolve_sample_fanout():
    from app.analysis.relationship_validator import validate_full_table_relationships

    _, evidence, snapshot = _evidence()
    evidence["relationships"][0].update({
        "validation_status": "ambiguous_shared_value_fanout",
        "max_shared_value_fanout": 3,
        "independent_static_sql_join": True,
        "static_sql_join_evidence": [{
            "module_schema": "lab",
            "module_name": "vx",
            "join_type": "INNER",
            "select_id": "select:1",
        }],
        "from_table": {"schema": "s", "table": "x", "column": "A1"},
        "to_table": {"schema": "s", "table": "y", "column": "B7"},
    })
    cursor = FakeCursor(counts=[(6, 3, 6, 0, 3, 2, 1, 6)])

    result = validate_full_table_relationships(
        FakeConnection(cursor), evidence, snapshot,
    )

    link = result["relationships"][0]
    assert link["full_table_verified"] is True
    assert link["validation_status"] == "validated_full_scope_read_only_join"
    assert link["full_table_validation_status"] == "validated"
    assert len(cursor.calls) == 1
