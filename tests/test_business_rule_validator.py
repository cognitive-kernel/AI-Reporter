from app.analysis.business_rule_validator import validate_database_constraints


class FakeCursor:
    def __init__(self, value=0):
        self.value = value
        self.sql = []
        self.closed = False

    def execute(self, sql):
        self.sql.append(sql)

    def fetchone(self):
        return (self.value,)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.value = cursor
        self.timeout = None

    def cursor(self):
        return self.value


def _snapshot():
    return {"catalog": {
        "table_details": [
            {"schema_name": "dbo", "table_name": "OrderLine"},
            {"schema_name": "dbo", "table_name": "OrderHeader"},
        ],
        "columns": [
            {"schema_name": "dbo", "object_name": "OrderLine", "column_name": "HeaderId"},
            {"schema_name": "dbo", "object_name": "OrderHeader", "column_name": "Id"},
        ],
        "foreign_keys": [
            {"foreign_key_name": "FK_Line_Header", "parent_schema": "dbo",
             "parent_table": "OrderLine", "parent_column": "HeaderId",
             "referenced_schema": "dbo", "referenced_table": "OrderHeader",
             "referenced_column": "Id", "is_disabled": True, "is_not_trusted": True},
        ],
        "check_constraints": [
            {"name": "CK_OrderLine_Amount", "is_disabled": False,
             "is_not_trusted": False},
        ],
    }}


def test_untrusted_foreign_key_is_checked_with_aggregate_anti_join():
    cursor = FakeCursor(value=3)
    connection = FakeConnection(cursor)
    result = validate_database_constraints(connection, _snapshot(), timeout=9)

    fk = result["results"][0]
    assert fk["status"] == "orphan_rows_found"
    assert fk["violation_count"] == 3
    assert fk["validated"] is False
    assert "NOT EXISTS" in cursor.sql[0]
    assert "COUNT_BIG(*)" in cursor.sql[0]
    assert connection.timeout == 9
    assert cursor.closed is True


def test_trusted_foreign_key_uses_catalog_evidence_without_query():
    snapshot = _snapshot()
    snapshot["catalog"]["foreign_keys"][0]["is_disabled"] = False
    snapshot["catalog"]["foreign_keys"][0]["is_not_trusted"] = False
    cursor = FakeCursor()

    result = validate_database_constraints(FakeConnection(cursor), snapshot)

    assert result["results"][0]["status"] == "trusted_and_enabled"
    assert result["results"][0]["validated"] is True
    assert cursor.sql == []


def test_missing_catalog_columns_fail_closed():
    snapshot = _snapshot()
    snapshot["catalog"]["columns"] = []
    cursor = FakeCursor()

    result = validate_database_constraints(FakeConnection(cursor), snapshot)

    assert result["results"][0]["status"] == "insufficient_catalog_evidence"
    assert cursor.sql == []


def test_check_constraint_metadata_is_reported_without_claiming_semantic_validation():
    cursor = FakeCursor()
    result = validate_database_constraints(FakeConnection(cursor), _snapshot())

    check = result["results"][1]
    assert check["kind"] == "CHECK"
    assert check["status"] == "trusted_and_enabled"
    assert check["validated"] is False
    assert "not evaluated" in check["limitations"]


def test_invalid_limits_are_rejected():
    cursor = FakeCursor()
    try:
        validate_database_constraints(FakeConnection(cursor), _snapshot(), timeout=0)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid timeout must be rejected")
