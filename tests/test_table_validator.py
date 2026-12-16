from app.analysis.table_validator import validate_discovery_candidates


class FakeCursor:
    description = [("row_count",)]

    def __init__(self):
        self.closed = False
        self.sql = None

    def execute(self, sql):
        self.sql = sql
        assert sql.startswith("SELECT COUNT_BIG(*)")
        assert "DELETE" not in sql

    def fetchmany(self, size):
        return [(125,)]

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.calls = 0

    def cursor(self):
        self.calls += 1
        self.last_cursor = FakeCursor()
        return self.last_cursor


def _profile():
    return {
        "table_identity_map": {"T00001": {"schema": "RMS3", "table": "InvoiceItem"}},
        "tables": [{
            "table_id": "T00001",
            "schema": "RMS3",
            "table": "InvoiceItem",
            "sampled_rows": 8,
            "profiling_error": False,
            "columns": [
                {"column": "InvoiceDate", "data_type": "datetime",
                 "semantic_tokens": ["invoice", "date"]},
                {"column": "NetAmount", "data_type": "decimal",
                 "semantic_tokens": ["net", "amount"]},
                {"column": "ProductID", "data_type": "int",
                 "semantic_tokens": ["product", "id"]},
                {"column": "Quantity", "data_type": "decimal",
                 "semantic_tokens": ["quantity"]},
            ],
        }],
    }


def test_discovery_candidate_requires_live_count_and_recomputes_confidence():
    connection = FakeConnection()
    result = validate_discovery_candidates(
        connection,
        {"role": "sales", "tables": [{
            "table_id": "T00001", "reason": "model suggestion",
            "confidence": "high",
        }]},
        _profile(),
        {"catalog": {
            "table_details": [{"schema_name": "RMS3", "table_name": "InvoiceItem"}],
            "foreign_keys": [{
                "parent_schema": "RMS3", "parent_table": "InvoiceItem",
                "referenced_schema": "RMS3", "referenced_table": "Invoice",
            }],
        }},
    )
    candidate = result["tables"][0]
    assert candidate["validation"] == "live_row_count_checked"
    assert candidate["evidence"]["row_count"] == 125
    assert candidate["evidence"]["foreign_key_count"] == 1
    assert candidate["confidence"] == "low"
    assert candidate["business_meaning_validated"] is False
    assert candidate["evidence"]["business_meaning_validated"] is False
    assert connection.calls == 1
    assert connection.last_cursor.closed is True


def test_unknown_model_table_ids_are_rejected_without_sql():
    connection = FakeConnection()
    result = validate_discovery_candidates(
        connection, {"role": "sales", "tables": [{"table_id": "invented"}]},
        _profile(), {"catalog": {"foreign_keys": []}},
    )
    assert result["tables"] == []
    assert result["role"] == "unknown"
    assert result["rejected_candidates"][0]["reason"] == "unknown_table_id"
    assert connection.calls == 0


def test_opaque_candidate_is_not_given_sales_role_or_high_confidence_from_row_count():
    connection = FakeConnection()
    profile = _profile()
    profile["tables"][0]["columns"] = [
        {"column": "A1", "data_type": "decimal"},
        {"column": "B7", "data_type": "datetime2"},
    ]
    profile["table_identity_map"]["T00001"]["table"] = "X123"
    profile["tables"][0]["table"] = "X123"

    result = validate_discovery_candidates(
        connection,
        {"role": "unknown", "tables": [{"table_id": "T00001"}]},
        profile,
        {"catalog": {
            "table_details": [{"schema_name": "RMS3", "table_name": "X123"}],
            "foreign_keys": [],
        }},
    )

    candidate = result["tables"][0]
    assert candidate["validation"] == "live_row_count_checked"
    assert candidate["confidence"] == "low"
    assert candidate["business_meaning_validated"] is False
    assert candidate["evidence"]["date_column_count"] == 1
    assert candidate["evidence"]["numeric_column_count"] == 1
    assert "matched_signal_groups" not in candidate["evidence"]


def test_discovery_candidate_not_in_current_catalog_is_rejected_without_query():
    connection = FakeConnection()
    result = validate_discovery_candidates(
        connection,
        {"role": "unknown", "tables": [{"table_id": "T00001"}]},
        _profile(),
        {"catalog": {"table_details": [], "foreign_keys": []}},
    )

    assert result["tables"] == []
    assert result["rejected_candidates"][0]["reason"] == "not_in_current_catalog"
    assert connection.calls == 0
