from app.analysis.business_concept_validator import (
    validate_business_concept_candidates,
)


class FakeCursor:
    def __init__(self, row=(12, 10, 9)):
        self.row = row
        self.executed = []
        self.closed = False

    def execute(self, sql):
        self.executed.append(sql)

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.timeout = None

    def cursor(self):
        return self._cursor


def _inputs():
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "X_001"}},
        "tables": [{
            "table_id": "T1",
            "columns": [
                {"column": "C_01"},
                {"column": "C_02"},
            ],
        }],
    }
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "dbo", "table_name": "X_001"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "X_001", "column_name": "C_01"},
            {"schema_name": "dbo", "object_name": "X_001", "column_name": "C_02"},
        ],
    }}
    concepts = {"concepts": {"sales": [{"table_id": "T1", "validated": False}]}}
    return concepts, profile, snapshot


def test_validator_runs_aggregate_only_select_and_never_marks_business_meaning_valid():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()

    connection = FakeConnection(cursor)
    result = validate_business_concept_candidates(
        connection, concepts, profile, snapshot, timeout=17,
    )

    item = result["results"][0]
    assert item["status"] == "live_sql_verified"
    assert item["row_count"] == 12
    assert item["validated"] is False
    assert item["column_evidence"][0]["nonnull_count"] == 10
    assert "COUNT_BIG(*)" in cursor.executed[0]
    assert "C_01" in cursor.executed[0]
    assert "SELECT *" not in cursor.executed[0]
    assert connection.timeout == 17
    assert cursor.closed is True
    assert result["raw_values_disclosed"] is False


def test_validator_rejects_candidate_not_backed_by_catalog_without_querying():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    snapshot["catalog"]["table_details"] = []

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    assert result["results"][0]["status"] == "rejected"
    assert cursor.executed == []
    # No cursor is acquired when the catalog rejects the candidate.
    assert cursor.closed is False


def test_validator_ignores_columns_absent_from_catalog():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    snapshot["catalog"]["columns"] = []

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    assert result["results"][0]["status"] == "insufficient_evidence"
    assert cursor.executed == []


def test_validator_reports_empty_table_as_unvalidated():
    cursor = FakeCursor(row=(0, 0, 0))
    concepts, profile, snapshot = _inputs()

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    assert result["results"][0]["status"] == "empty_table"
    assert result["results"][0]["validated"] is False


def test_validator_accepts_new_concept_without_claiming_its_business_meaning():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    concepts["concepts"]["newly_inferred_concept"] = [{"table_id": "T1"}]

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )
    item = result["results"][1]
    assert item["status"] == "live_sql_verified"
    assert item["validated"] is False
    assert item["concept_role_mapping_available"] is False
    assert item["validation_scope"] == (
        "candidate_table_row_presence_and_profiled_column_coverage_only"
    )
    assert {column["role"] for column in item["column_evidence"]} == {
        "profiled_column"
    }

    try:
        validate_business_concept_candidates(
            FakeConnection(cursor), concepts, profile, snapshot, timeout=0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("invalid timeout must be rejected")



class DriverError(Exception):
    pass


class FailingCursor(FakeCursor):
    def execute(self, sql):
        self.executed.append(sql)
        raise DriverError("HYT00", "query timeout expired")


def test_validator_exposes_bounded_sql_diagnostics_without_marking_hypothesis_valid():
    cursor = FailingCursor()
    concepts, profile, snapshot = _inputs()

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    item = result["results"][0]
    assert item["status"] == "query_failed"
    assert item["error_type"] == "DriverError"
    assert item["sqlstate"] == "HYT00"
    assert item["error_message"] == "query timeout expired"
    assert item["validated"] is False
    assert cursor.closed is True



def test_validator_stops_remaining_candidates_when_total_time_budget_is_exhausted(monkeypatch):
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    concepts["concepts"]["purchase"] = [{"table_id": "T1"}]
    ticks = iter([0.0, 0.0, 2.0, 2.0])
    monkeypatch.setattr(
        "app.analysis.business_concept_validator.time.monotonic",
        lambda: next(ticks),
    )

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
        timeout=10, max_elapsed_seconds=1,
    )

    assert len(cursor.executed) == 1
    assert [item["status"] for item in result["results"]] == [
        "live_sql_verified", "not_attempted_time_budget",
    ]
    assert result["attempted_candidate_count"] == 1
    assert result["time_budget_exhausted"] is True
    assert result["results"][1]["validated"] is False
    assert cursor.closed is True


def test_validator_reports_candidates_omitted_by_candidate_limit():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    concepts["concepts"]["purchase"] = [{"table_id": "T1"}]

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot, max_candidates=1,
    )

    assert result["candidate_count"] == 2
    assert result["candidate_limit_truncated_count"] == 1
    assert len(result["results"]) == 1



def test_validator_checks_only_columns_referenced_by_open_vocabulary_hypothesis():
    cursor = FakeCursor(row=(12, 9))
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "X_001"}},
        "tables": [{
            "table_id": "T1",
            "columns": [{"column": "C_01"}, {"column": "C_02"}],
        }],
    }
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "dbo", "table_name": "X_001"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "X_001", "column_name": "C_01"},
            {"schema_name": "dbo", "object_name": "X_001", "column_name": "C_02"},
        ],
    }}
    hypotheses = {"concepts": {
        "an arbitrary inferred concept": [{
            "table_id": "T1", "column_ids": ["T1:C0002"],
        }]
    }}

    result = validate_business_concept_candidates(
        FakeConnection(cursor), hypotheses, profile, snapshot,
    )

    item = result["results"][0]
    assert item["status"] == "live_sql_verified"
    assert len(item["column_evidence"]) == 1
    assert item["column_evidence"][0]["column"] == "C_02"
    assert "C_02" in cursor.executed[0]
    assert "C_01" not in cursor.executed[0]
    assert item["validated"] is False


def test_validator_rejects_hypothesis_with_no_valid_opaque_column_references():
    cursor = FakeCursor()
    concepts, profile, snapshot = _inputs()
    concepts["concepts"]["new_concept"] = [{
        "table_id": "T1", "column_ids": ["T1:C9999"],
    }]

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    item = result["results"][1]
    assert item["status"] == "insufficient_evidence"
    assert item["validated"] is False
    assert len(cursor.executed) == 1



def test_validator_independently_reports_supporting_and_contradicting_constraints():
    cursor = FakeCursor(row=(12, 10, 3, 1, 100, 50, 20))
    profile = {
        "table_identity_map": {"T1": {"schema": "dbo", "table": "X_001"}},
        "tables": [{
            "table_id": "T1",
            "columns": [{"column": "C_01", "data_type": "decimal"}],
        }],
    }
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "dbo", "table_name": "X_001"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "X_001", "column_name": "C_01"},
        ],
    }}
    hypotheses = {"concepts": {
        "an arbitrary inferred concept": [{
            "table_id": "T1",
            "column_ids": ["T1:C0001"],
            "validation_plan": {"checks": [
                {"column_id": "T1:C0001", "metric": "distinct_ratio",
                 "operator": "lte", "value": 0.4},
                {"column_id": "T1:C0001", "metric": "mean",
                 "operator": "gte", "value": 100},
            ]},
        }]
    }}

    result = validate_business_concept_candidates(
        FakeConnection(cursor), hypotheses, profile, snapshot,
    )

    item = result["results"][0]
    assert item["hypothesis_test_status"] == "mixed_evidence"
    assert len(item["supporting_evidence"]) == 1
    assert len(item["contradicting_evidence"]) == 1
    assert item["supporting_evidence"][0]["actual"] == 0.3
    assert item["contradicting_evidence"][0]["actual"] == 50
    assert item["validated"] is False
    assert item["validated_business_meaning"] is False
    assert "COUNT(DISTINCT [C_01])" in cursor.executed[0]
    assert "STDEV(TRY_CONVERT(float,[C_01]))" in cursor.executed[0]
    assert item["raw_values_disclosed"] is False


def test_validator_rejects_plan_checks_for_unreferenced_or_invalid_columns():
    cursor = FakeCursor(row=(12, 10, 9))
    concepts, profile, snapshot = _inputs()
    concepts["concepts"]["sales"][0].update({
        "column_ids": ["T1:C0001"],
        "validation_plan": {"checks": [
            {"column_id": "T1:C9999", "metric": "mean", "operator": "gte", "value": 1},
            {"column_id": "T1:C0001", "metric": "unknown_metric", "operator": "gte", "value": 1},
        ]},
    })

    result = validate_business_concept_candidates(
        FakeConnection(cursor), concepts, profile, snapshot,
    )

    item = result["results"][0]
    assert item["validation_plan_check_count"] == 0
    assert item["hypothesis_test_status"] == "measured_without_falsifiable_plan"
    assert item["validated_business_meaning"] is False
