from datetime import date, datetime
from decimal import Decimal

import pytest

from app.analysis.data_profiler import DataProfiler, _value_kind, deep_profile_table_key


class FakeCursor:
    description = [("created",), ("amount",), ("secret",)]

    def __init__(self):
        self.sql = []
        self.closed = False

    def execute(self, query):
        self.sql.append(query)
        assert query.lstrip().upper().startswith("SELECT TOP")
        assert "UPDATE" not in query.upper()
        assert "[secret]" not in query

    def fetchmany(self, size):
        return [(datetime(2025, 1, 1), 1250, "private-value")]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.fake_cursor = FakeCursor()
        self.timeout = None

    def cursor(self):
        return self.fake_cursor


def test_profiles_actual_values_without_returning_raw_cells_or_sensitive_columns():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "x", "table_name": "opaque_1",
                           "approximate_row_count": 12}],
        "columns": [
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "created",
             "data_type": "datetime2"},
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "amount",
             "data_type": "decimal"},
            {"schema_name": "x", "object_name": "opaque_1", "column_name": "secret",
             "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    assert result["profiled_table_count"] == 1
    assert result["tables"][0]["columns"][0]["sample_value_kinds"]["date"] == 1
    assert result["tables"][0]["columns"][1]["sample_value_kinds"]["numeric"] == 1
    assert result["tables"][0]["columns"][0]["column"] == "created"
    assert result["tables"][0]["table"] == "opaque_1"
    assert result["tables"][0]["object_type"] == "USER_TABLE"
    assert result["raw_values_disclosed"] is False
    assert "private-value" not in repr(result)
    assert "[secret]" not in connection.fake_cursor.sql[0]
    assert connection.fake_cursor.closed is True


def test_profiles_only_selected_tables_and_keeps_stable_catalog_table_ids():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "first"},
            {"schema_name": "s", "table_name": "second"},
            {"schema_name": "s", "table_name": "third"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": name,
             "column_name": "amount", "data_type": "decimal"}
            for name in ("first", "second", "third")
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler().profile(
        connection, snapshot, table_keys=[("S", "SECOND")]
    )

    assert [item["table"] for item in result["tables"]] == ["second"]
    assert result["tables"][0]["table_id"] == "T00002"
    assert result["profile_scope"] == "selected_tables"
    assert result["selected_table_count"] == 1
    assert result["total_table_count"] == 3
    assert result["table_truncated"] is False
    assert connection.fake_cursor.sql
    assert all("FROM [s].[second]" in sql for sql in connection.fake_cursor.sql)


def test_profiles_tables_even_when_names_have_no_business_keywords():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "z", "table_name": "t_908"}],
        "columns": [{"schema_name": "z", "object_name": "t_908",
                     "column_name": "c_1", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    table = result["tables"][0]
    assert result["table_identity_map"][table["table_id"]]["table"] == "t_908"
    assert table["columns"][0]["column"] == "c_1"
    assert "semantic_tokens" not in table
    assert "semantic_tokens" not in table["columns"][0]


class FailingCursor(FakeCursor):
    def execute(self, query):
        raise RuntimeError("permission denied")


class FailingConnection:
    timeout = None

    def cursor(self):
        return FailingCursor()


def test_profiler_records_query_failures_without_leaking_error_details():
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "t"}],
        "columns": [{"schema_name": "s", "object_name": "t",
                     "column_name": "c", "data_type": "int"}],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(FailingConnection(), snapshot)
    assert result["profiled_table_count"] == 0
    assert result["failed_table_count"] == 1
    assert result["tables"][0]["profiling_error"] is True
    assert result["failures"] == [{"schema": "s", "table": "t",
                                   "error": "RuntimeError"}]


def test_profiler_skips_tables_without_safe_columns():
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "no_columns"},
            {"schema_name": "s", "table_name": "sensitive_only"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": "sensitive_only",
             "column_name": "password_hash", "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(FakeConnection(), snapshot)
    assert result["profiled_table_count"] == 2
    assert len(result["tables"]) == 2
    assert result["tables"][1]["profiled_column_count"] == 0


def test_profiler_marks_truncated_catalog_and_limits_table_scan():
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "first"},
            {"schema_name": "s", "table_name": "second"},
        ],
        "columns": [{"schema_name": "s", "object_name": "first",
                     "column_name": "amount", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    result = DataProfiler(max_tables=1).profile(FakeConnection(), snapshot)
    assert result["truncated"] is True
    assert result["total_table_count"] == 2
    assert result["profiled_table_count"] == 1
    assert "table_scan_limit_or_time_budget" in result["truncation_reasons"]


@pytest.mark.parametrize(("value", "expected"), [
    (None, "null"),
    (date(2025, 1, 1), "date"),
    (True, "boolean"),
    (Decimal("12.5"), "numeric"),
    (b"binary", "binary"),
    ("   ", "empty"),
    ("2025-01-01", "date_like"),
    ("1,250.50", "numeric_like"),
    ("person@example.com", "email_like"),
    ("+49 123 456 789", "phone_like"),
    ("ordinary text", "text"),
])
def test_value_kind_classification(value, expected):
    assert _value_kind(value) == expected



def test_sample_statistics_include_numeric_distribution_without_raw_values():
    connection = FakeConnection()
    connection.fake_cursor.fetchmany = lambda size: [
        (datetime(2025, 1, 1), Decimal("10.0"), "alpha"),
        (datetime(2025, 1, 2), Decimal("20.0"), "beta"),
        (None, Decimal("30.0"), "alpha"),
    ]
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "metrics"}],
        "columns": [
            {"schema_name": "s", "object_name": "metrics", "column_name": "created",
             "data_type": "datetime2"},
            {"schema_name": "s", "object_name": "metrics", "column_name": "amount",
             "data_type": "decimal"},
            {"schema_name": "s", "object_name": "metrics", "column_name": "label",
             "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler(sample_rows=3).profile(connection, snapshot)
    columns = {item["column"]: item for item in result["tables"][0]["columns"]}
    amount = columns["amount"]
    assert amount["sample_min"] == 10.0
    assert amount["sample_max"] == 30.0
    assert amount["sample_mean"] == 20.0
    assert amount["sample_stddev"] == pytest.approx(8.1649658)
    assert amount["sample_null_count"] == 0
    assert amount["sample_distinct_count"] == 3
    created = columns["created"]
    assert created["sample_min"] == "2025-01-01T00:00:00"
    assert created["sample_max"] == "2025-01-02T00:00:00"
    label = columns["label"]
    assert label["sample_min_length"] == 4
    assert label["sample_max_length"] == 5
    assert "alpha" not in repr(result)
    assert "beta" not in repr(result)


def test_sample_statistics_report_null_and_distinct_ratios():
    from app.analysis.data_profiler import _sample_statistics

    stats = _sample_statistics([1, 1, None, 2], 4, "int")
    assert stats["sample_null_count"] == 1
    assert stats["sample_null_ratio"] == 0.25
    assert stats["sample_distinct_count"] == 2
    assert stats["sample_distinct_ratio"] == pytest.approx(2 / 3)


def test_profiler_does_not_assign_roles_from_column_names():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "sales", "table_name": "invoice_line"}],
        "columns": [
            {"schema_name": "sales", "object_name": "invoice_line",
             "column_name": "DiscountAmount", "data_type": "decimal"},
            {"schema_name": "sales", "object_name": "invoice_line",
             "column_name": "TaxAmount", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}
    result = DataProfiler().profile(connection, snapshot)
    roles = {item["column"]: item["semantic_roles"]
             for item in result["tables"][0]["columns"]}

    assert roles == {"DiscountAmount": [], "TaxAmount": []}


def test_numeric_profile_preserves_large_decimal_precision():
    from app.analysis.data_profiler import _sample_statistics

    stats = _sample_statistics(
        [Decimal("9007199254740993.01"), Decimal("9007199254740993.03")],
        2, "decimal",
    )
    assert stats["sample_min"] == Decimal("9007199254740993.01")
    assert stats["sample_max"] == Decimal("9007199254740993.03")
    assert stats["sample_mean"] == Decimal("9007199254740993.02")


@pytest.mark.parametrize("column_name", [
    "EmailAddress", "PhoneNumber", "Mobile", "IBAN", "BankAccountNumber",
    "CreditCardNumber", "DateOfBirth", "NationalID", "FirstName", "LastName",
    "شماره_حساب", "شماره_شبا", "تاریخ_تولد", "نام_خانوادگی", "نشانی",
])
def test_profiler_excludes_sensitive_identity_and_financial_columns(column_name):
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "records"}],
        "columns": [
            {"schema_name": "s", "object_name": "records",
             "column_name": column_name, "data_type": "nvarchar"},
            {"schema_name": "s", "object_name": "records",
             "column_name": "safe_metric", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler().profile(connection, snapshot)

    assert [item["column"] for item in result["tables"][0]["columns"]] == ["safe_metric"]
    assert column_name not in connection.fake_cursor.sql[0]


def test_profiler_exposes_effective_policy_and_supports_custom_sensitive_patterns():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "records"}],
        "columns": [
            {"schema_name": "s", "object_name": "records",
             "column_name": "internal_code", "data_type": "nvarchar"},
            {"schema_name": "s", "object_name": "records",
             "column_name": "amount", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(
        sample_rows=3,
        max_tables=10,
        sensitive_name_patterns=(r"internal",),
        excluded_types={"xml", "image"},
    ).profile(connection, snapshot)

    assert [item["column"] for item in result["tables"][0]["columns"]] == ["amount"]
    assert result["sampling_policy"]["sample_rows_per_table"] == 3
    assert result["sampling_policy"]["max_tables"] == 10
    assert result["sampling_policy"]["sensitive_name_filter_enabled"] is True
    assert result["sampling_policy"]["excluded_sql_types"] == ["image", "xml"]


def test_profiler_does_not_treat_pin_substring_inside_shipping_as_sensitive():
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "orders"}],
        "columns": [{"schema_name": "s", "object_name": "orders",
                     "column_name": "shipping_method", "data_type": "nvarchar"}],
        "foreign_keys": [],
    }}

    result = DataProfiler().profile(FakeConnection(), snapshot)

    assert [item["column"] for item in result["tables"][0]["columns"]] == [
        "shipping_method"
    ]


def test_profiler_discovers_value_links_between_opaque_columns():
    class MultiTableCursor:
        def __init__(self):
            self.sql = []
            self.closed = False

        def execute(self, query):
            self.sql.append(query)

        def fetchmany(self, size):
            if "[opaque_parent]" in self.sql[-1]:
                return [(101,), (102,), (103,), (104,)]
            return [(101,), (102,), (103,), (999,)]

        def close(self):
            self.closed = True

    class MultiTableConnection:
        def __init__(self):
            self.value = MultiTableCursor()

        def cursor(self):
            return self.value

    connection = MultiTableConnection()
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "opaque_parent"},
            {"schema_name": "s", "table_name": "unrelated_name"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": "opaque_parent",
             "column_name": "A1", "data_type": "bigint"},
            {"schema_name": "s", "object_name": "unrelated_name",
             "column_name": "B7", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(sample_rows=4).profile(connection, snapshot)

    links = result["data_relationships"]["relationships"]
    assert len(links) == 1
    assert links[0]["evidence_type"] == "sampled_value_overlap"
    assert links[0]["from_table"]["column"] == "A1"
    assert links[0]["to_table"]["column"] == "B7"
    assert links[0]["verified"] is False
    assert result["raw_values_disclosed"] is False
    assert "101" not in repr(result["data_relationships"])
    assert "values" not in result["data_relationships"]["relationships"][0]
    assert connection.value.closed is True


def test_profiler_applies_a_bounded_query_timeout():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "t"}],
        "columns": [{"schema_name": "s", "object_name": "t",
                     "column_name": "amount", "data_type": "decimal"}],
        "foreign_keys": [],
    }}

    result = DataProfiler(query_timeout_seconds=7).profile(connection, snapshot)

    assert connection.timeout == 7
    assert result["sampling_policy"]["query_timeout_seconds"] == 7


def test_profiler_limits_columns_per_table_and_reports_column_truncation():
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "wide"}],
        "columns": [
            {"schema_name": "s", "object_name": "wide",
             "column_name": f"column_{i}", "data_type": "decimal"}
            for i in range(3)
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(max_columns=2).profile(FakeConnection(), snapshot)

    assert result["tables"][0]["profiled_column_count"] == 2
    assert result["tables"][0]["column_profile_truncated"] is True
    assert result["column_truncated_table_count"] == 1
    assert result["truncated"] is True
    assert result["sampling_policy"]["max_columns_per_table"] == 2
    assert result["sampling_policy"]["sample_is_statistically_representative"] is False


def test_profiler_stops_when_global_time_budget_is_exhausted(monkeypatch):
    ticks = iter([0.0, 2.0])
    monkeypatch.setattr("app.analysis.data_profiler.time.monotonic", lambda: next(ticks))
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "first"}],
        "columns": [{"schema_name": "s", "object_name": "first",
                     "column_name": "amount", "data_type": "decimal"}],
        "foreign_keys": [],
    }}

    result = DataProfiler(max_elapsed_seconds=1).profile(FakeConnection(), snapshot)

    assert result["budget_exhausted"] is True
    assert result["processed_table_count"] == 0
    assert result["truncated"] is True
    assert result["tables"] == []


def test_profiler_routes_static_sql_join_hypotheses_through_live_validator(monkeypatch):
    from app.analysis import relationship_validator

    captured = {}

    def static_candidates(module_analysis, identity_map, sampled_columns):
        captured["module_analysis"] = module_analysis
        captured["identities"] = identity_map
        return [{
            "from_table_id": "T00001", "to_table_id": "T00002",
            "from_table": {"schema": "s", "table": "x", "column": "A1"},
            "to_table": {"schema": "s", "table": "y", "column": "B7"},
            "evidence_type": "static_sql_join", "verified": False,
        }]

    def validate(connection, sampled, evidence, snapshot, **kwargs):
        captured["validation_evidence"] = evidence
        captured["validation_budget"] = kwargs["max_relationships"]
        return evidence

    monkeypatch.setattr(
        relationship_validator, "build_static_sql_join_hypotheses", static_candidates
    )
    monkeypatch.setattr(
        relationship_validator, "validate_sample_value_relationships", validate
    )
    module_analysis = {"modules": [{"name": "vw_x_y"}]}
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "x"},
            {"schema_name": "s", "table_name": "y"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": "x", "column_name": "A1",
             "data_type": "int"},
            {"schema_name": "s", "object_name": "y", "column_name": "B7",
             "data_type": "int"},
        ],
        "foreign_keys": [],
    }, "module_analysis": module_analysis}

    result = DataProfiler().profile(FakeConnection(), snapshot)

    assert captured["module_analysis"] is module_analysis
    assert captured["identities"]["T00001"] == {"schema": "s", "table": "x"}
    assert captured["validation_evidence"]["relationships"][0]["evidence_type"] == (
        "static_sql_join"
    )
    assert captured["validation_budget"] == 20
    assert result["data_relationships"]["static_sql_join_candidate_count"] == 1
    assert result["data_relationships"]["static_sql_join_validation_candidate_count"] == 1



def test_second_pass_deep_profiles_data_shaped_opaque_tables_without_raw_values():
    connection = FakeConnection()
    connection.fake_cursor.fetchmany = lambda size: [(Decimal("1250"), "private-value")]
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "t_opaque"}],
        "columns": [
            {"schema_name": "s", "object_name": "t_opaque",
             "column_name": "x_01", "data_type": "decimal"},
            {"schema_name": "s", "object_name": "t_opaque",
             "column_name": "y_02", "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(
        deep_profile_max_tables=1,
        deep_profile_max_columns=10,
        deep_sample_rows=64,
    ).profile(connection, snapshot)

    table = result["tables"][0]
    columns = {item["column"]: item for item in table["columns"]}
    assert table["deep_profile_status"] == "sampled"
    assert table["deep_sampled_rows"] == 1
    assert table["deep_profiled_column_count"] == 2
    assert columns["x_01"]["deep_sample_min"] == 1250
    assert result["deep_profile"]["attempted_table_count"] == 1
    assert result["deep_profile"]["raw_values_disclosed"] is False
    assert "private-value" not in repr(result)
    assert "t_opaque" in connection.fake_cursor.sql[-1]
    assert "[x_01]" in connection.fake_cursor.sql[-1]
    assert "[y_02]" in connection.fake_cursor.sql[-1]


def test_second_pass_deep_profile_reports_candidate_limit_truncation():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "opaque_a"},
            {"schema_name": "s", "table_name": "opaque_b"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": "opaque_a",
             "column_name": "x1", "data_type": "decimal"},
            {"schema_name": "s", "object_name": "opaque_b",
             "column_name": "x2", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(
        deep_profile_max_tables=1,
        deep_sample_rows=16,
    ).profile(connection, snapshot)

    assert result["deep_profile"]["candidate_table_count"] == 2
    assert result["deep_profile"]["selected_table_count"] == 1
    assert result["deep_profile"]["truncated"] is True


class RepeatedCategoryCursor:
    def __init__(self):
        self.sql = []
        self.closed = False

    def execute(self, query):
        self.sql.append(query)
        assert query.lstrip().upper().startswith("SELECT TOP")

    def fetchmany(self, size):
        return [
            ("approved",), ("approved",), ("approved",), ("approved",),
            ("pending",), ("pending",), ("pending",), ("closed",),
        ]

    def close(self):
        self.closed = True


class RepeatedCategoryConnection:
    def __init__(self):
        self.fake_cursor = RepeatedCategoryCursor()
        self.timeout = None

    def cursor(self):
        return self.fake_cursor


def test_deep_profile_extracts_value_terms_for_opaque_text_only_table():
    connection = RepeatedCategoryConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "x_01"}],
        "columns": [{
            "schema_name": "s", "object_name": "x_01",
            "column_name": "c_01", "data_type": "nvarchar",
        }],
        "foreign_keys": [],
    }}

    result = DataProfiler(deep_profile_max_tables=1).profile(connection, snapshot)

    table = result["tables"][0]
    semantics = table["columns"][0]["sample_value_semantics"]
    assert table["deep_profile_status"] == "sampled"
    assert semantics["observed_tokens"] == ["approved", "pending"]
    assert semantics["observed_token_frequencies"] == {
        "approved": 4, "pending": 3,
    }
    assert "x_01" not in semantics["observed_tokens"]
    assert result["raw_values_disclosed"] is False
    assert "closed" not in semantics["observed_tokens"]


def test_profiler_emits_ephemeral_table_queue_and_per_table_progress():
    events = []
    snapshot = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "first"},
            {"schema_name": "s", "table_name": "second"},
        ],
        "columns": [],
        "foreign_keys": [],
    }}
    DataProfiler().profile(FakeConnection(), snapshot, progress_callback=events.append)
    assert events[0]["stage"] == "data_profiling"
    assert events[0]["table_queue"] == ["s.first", "s.second"]
    assert [item["current_table"] for item in events if "current_table" in item] == ["s.first", "s.second"]
    assert [item["processed_tables"] for item in events if "current_table" in item] == [1, 2]
    assert [item["completed_table"] for item in events if "completed_table" in item] == ["s.first", "s.second"]


def test_deep_profile_pass_has_no_fixed_24_table_ceiling_when_budget_allows():
    connection = FakeConnection()
    table_details = [
        {"schema_name": "s", "table_name": f"opaque_{index:02d}"}
        for index in range(30)
    ]
    columns = [
        {
            "schema_name": "s",
            "object_name": f"opaque_{index:02d}",
            "column_name": "value",
            "data_type": "decimal",
        }
        for index in range(30)
    ]
    snapshot = {
        "catalog": {
            "table_details": table_details,
            "columns": columns,
            "foreign_keys": [],
        }
    }

    result = DataProfiler().profile(connection, snapshot)

    deep = result["deep_profile"]
    assert deep["candidate_table_count"] == 30
    assert deep["selected_table_count"] == 30
    assert deep["attempted_table_count"] == 30
    assert deep["truncated"] is False
    assert all(item["deep_profile_status"] == "sampled" for item in result["tables"])


def test_deep_profile_checkpoint_reuses_unchanged_table_and_tracks_queue():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "opaque"}],
        "columns": [{"schema_name": "s", "object_name": "opaque",
                     "column_name": "measure", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    checkpoints = {}
    queue_events = []

    def load(key, fingerprint):
        return checkpoints.get((key, fingerprint))

    def save(key, fingerprint, payload):
        checkpoints[(key, fingerprint)] = payload

    first = DataProfiler().profile(
        connection, snapshot, checkpoint_load=load, checkpoint_save=save,
        queue_callback=queue_events.append,
    )
    assert first["deep_profile"]["attempted_table_count"] == 1
    assert first["deep_profile"]["pending_table_count"] == 0
    assert queue_events[-1]["completed_table_keys"] == ['["s","opaque"]']

    second_connection = FakeConnection()
    second = DataProfiler().profile(
        second_connection, snapshot, checkpoint_load=load, checkpoint_save=save,
        queue_callback=queue_events.append,
    )
    assert second["deep_profile"]["reused_table_count"] == 1
    assert second["deep_profile"]["attempted_table_count"] == 0
    assert second["deep_profile"]["pending_table_count"] == 0
    # The unchanged table is read once for the shallow profile, not a second time.
    assert len(second_connection.fake_cursor.sql) == 1



def test_deep_profile_checkpoint_fingerprint_invalidates_changed_table():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "opaque"}],
        "columns": [{"schema_name": "s", "object_name": "opaque",
                     "column_name": "measure", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    checkpoints = {}

    def load(key, fingerprint):
        return checkpoints.get((key, fingerprint))

    def save(key, fingerprint, payload):
        checkpoints[(key, fingerprint)] = payload

    DataProfiler().profile(
        connection, snapshot, checkpoint_load=load, checkpoint_save=save
    )

    changed = {
        "catalog": {
            "table_details": [{"schema_name": "s", "table_name": "opaque"}],
            "columns": [{"schema_name": "s", "object_name": "opaque",
                         "column_name": "measure", "data_type": "float"}],
            "foreign_keys": [],
        }
    }
    refreshed = DataProfiler().profile(
        FakeConnection(), changed, checkpoint_load=load, checkpoint_save=save
    )
    assert refreshed["deep_profile"]["reused_table_count"] == 0
    assert refreshed["deep_profile"]["attempted_table_count"] == 1



def test_deep_profile_resume_reports_budget_exhaustion_and_pending_tables(monkeypatch):
    ticks = iter([0.0, 2.0, 2.0])
    monkeypatch.setattr("app.analysis.data_profiler.time.monotonic", lambda: next(ticks))
    profile = {"tables": [{
        "schema": "s", "table": "pending", "table_id": "T00001",
        "sampled_rows": 8,
        "columns": [{
            "column": "x", "data_type": "decimal",
            "sample_non_null_count": 8, "sample_distinct_count": 8,
            "sample_distinct_ratio": 1.0, "sample_value_kinds": {"numeric": 8},
        }],
    }]}
    queue = []
    summary = DataProfiler(
        deep_profile_max_elapsed_seconds=1,
    ).resume_deep_profiles(
        FakeConnection(), profile, queue_callback=queue.append
    )

    assert summary["budget_exhausted"] is True
    assert summary["pending_table_count"] == 1
    assert summary["pending_table_keys"] == ['["s","pending"]']
    assert profile["truncated"] is True
    assert queue[-1]["pending_table_keys"] == ['["s","pending"]']


def test_deep_profile_queue_adds_new_tables_without_reprofiling_completed_ones():
    base = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "existing"}],
        "columns": [{"schema_name": "s", "object_name": "existing",
                     "column_name": "value", "data_type": "decimal"}],
        "foreign_keys": [],
    }}
    checkpoints = {}
    def load(key, fingerprint):
        return checkpoints.get((key, fingerprint))

    def save(key, fingerprint, payload):
        checkpoints[(key, fingerprint)] = payload

    DataProfiler().profile(
        FakeConnection(), base, checkpoint_load=load, checkpoint_save=save
    )

    expanded = {"catalog": {
        "table_details": [
            {"schema_name": "s", "table_name": "existing"},
            {"schema_name": "s", "table_name": "new_table"},
        ],
        "columns": [
            {"schema_name": "s", "object_name": name,
             "column_name": "value", "data_type": "decimal"}
            for name in ("existing", "new_table")
        ],
        "foreign_keys": [],
    }}
    events = []
    result = DataProfiler().profile(
        FakeConnection(), expanded, checkpoint_load=load, checkpoint_save=save,
        queue_callback=events.append,
    )

    assert result["deep_profile"]["candidate_table_count"] == 2
    assert result["deep_profile"]["reused_table_count"] == 1
    assert result["deep_profile"]["attempted_table_count"] == 1
    assert result["deep_profile"]["pending_table_count"] == 0
    assert set(events[-1]["candidate_table_keys"]) == {'["s","existing"]', '["s","new_table"]'}
    assert events[-1]["completed_table_count"] == 2


def test_deep_profile_table_checkpoint_keys_do_not_collide_on_dotted_identifiers():
    assert deep_profile_table_key("a.b", "c") != deep_profile_table_key("a", "b.c")



def test_profiles_views_in_a_separate_identity_namespace():
    connection = FakeConnection()
    snapshot = {"catalog": {
        "view_details": [{"schema_name": "reporting", "table_name": "opaque_view"}],
        "columns": [
            {"schema_name": "reporting", "object_name": "opaque_view",
             "column_name": "created", "data_type": "datetime2"},
            {"schema_name": "reporting", "object_name": "opaque_view",
             "column_name": "amount", "data_type": "decimal"},
            {"schema_name": "reporting", "object_name": "opaque_view",
             "column_name": "secret", "data_type": "nvarchar"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler().profile_views(connection, snapshot)

    assert result["total_view_count"] == 1
    assert result["profiled_view_count"] == 1
    assert result["views"][0]["table_id"] == "V00001"
    assert result["views"][0]["object_type"] == "VIEW"
    assert result["raw_values_disclosed"] is False
    assert "private-value" not in repr(result)



def test_table_profile_checkpoint_skips_completed_table_and_never_persists_raw_samples():
    saved = {}

    def load(key, fingerprint):
        entry = saved.get(key)
        if entry and entry["fingerprint"] == fingerprint:
            return entry["payload"]
        return None

    def save(key, fingerprint, payload):
        saved[key] = {"fingerprint": fingerprint, "payload": payload}

    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "opaque_table"}],
        "columns": [
            {"schema_name": "s", "object_name": "opaque_table",
             "column_name": "amount", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}
    first_connection = FakeConnection()
    first_connection.fake_cursor.fetchmany = lambda _size: [(100,), (200,), (300,)]
    first = DataProfiler(deep_profile_max_tables=0).profile(
        first_connection,
        snapshot,
        table_checkpoint_save=save,
    )

    assert first["profiled_table_count"] == 1
    assert len(first_connection.fake_cursor.sql) == 1
    checkpoint = next(iter(saved.values()))["payload"]
    assert checkpoint["profile"]["table"] == "opaque_table"
    assert checkpoint["sample_value_sets"]
    assert all("raw_values" not in item for item in checkpoint["sample_value_sets"])
    assert "private-value" not in repr(checkpoint)

    second_connection = FakeConnection()
    second = DataProfiler(deep_profile_max_tables=0).profile(
        second_connection,
        snapshot,
        table_checkpoint_load=load,
        table_checkpoint_save=save,
    )

    assert second["profiled_table_count"] == 1
    assert second_connection.fake_cursor.sql == []
    assert second["tables"][0]["table_id"] == "T00001"


def test_failed_table_profile_is_not_checkpointed_as_complete():
    saved = []
    snapshot = {"catalog": {
        "table_details": [{"schema_name": "s", "table_name": "unavailable"}],
        "columns": [
            {"schema_name": "s", "object_name": "unavailable",
             "column_name": "amount", "data_type": "decimal"},
        ],
        "foreign_keys": [],
    }}

    result = DataProfiler(deep_profile_max_tables=0).profile(
        FailingConnection(),
        snapshot,
        table_checkpoint_save=lambda *args: saved.append(args),
    )

    assert result["failed_table_count"] == 1
    assert saved == []
