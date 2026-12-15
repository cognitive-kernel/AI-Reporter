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
        {"catalog": {"foreign_keys": [{
            "parent_schema": "RMS3", "parent_table": "InvoiceItem",
            "referenced_schema": "RMS3", "referenced_table": "Invoice",
        }]}},
    )
    candidate = result["tables"][0]
    assert candidate["validation"] == "live_sql_verified"
    assert candidate["evidence"]["row_count"] == 125
    assert candidate["evidence"]["foreign_key_count"] == 1
    assert candidate["confidence"] == "high"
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
