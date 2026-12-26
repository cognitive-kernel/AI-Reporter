import pytest

from app.analysis.query_reference_validator import (
    UnknownDatabaseReference,
    validate_query_references,
)


def _snapshot():
    return {"catalog": {
        "objects": [
            {"schema_name": "dbo", "name": "Orders",
             "type": "U", "type_desc": "USER_TABLE"},
            {"schema_name": "reporting", "name": "vw_orders",
             "type": "V", "type_desc": "VIEW"},
        ],
        "table_details": [{"schema_name": "dbo", "table_name": "Orders"}],
        "columns": [
            {"schema_name": "dbo", "object_name": "Orders", "column_name": "id"},
            {"schema_name": "dbo", "object_name": "Orders", "column_name": "total"},
            {"schema_name": "reporting", "object_name": "vw_orders", "column_name": "order_id"},
        ],
    }}


def test_query_reference_validator_accepts_catalog_table_and_alias_columns():
    sql = "SELECT o.id, o.total FROM dbo.Orders AS o"

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_rejects_table_not_in_snapshot():
    with pytest.raises(UnknownDatabaseReference, match="not present"):
        validate_query_references("SELECT id FROM dbo.FakeOrders", _snapshot())


def test_query_reference_validator_rejects_column_not_in_snapshot():
    with pytest.raises(UnknownDatabaseReference, match="Column is not present"):
        validate_query_references("SELECT o.secret FROM dbo.Orders AS o", _snapshot())


def test_query_reference_validator_accepts_cte_using_catalog_objects():
    sql = """
        WITH order_cte AS (
            SELECT id, total FROM dbo.Orders
        )
        SELECT order_cte.id FROM order_cte
    """

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_accepts_view_columns_from_catalog():
    sql = "SELECT v.order_id FROM reporting.vw_orders AS v"

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_allows_scalar_select_without_table():
    sql = "SELECT 1 AS value"

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_allows_scalar_select_without_catalog_identity():
    sql = "SELECT 1 AS health_check"

    assert validate_query_references(sql, {"catalog": {"columns": []}}) == sql


def test_query_reference_validator_rejects_unqualified_column_without_catalog_identity():
    with pytest.raises(UnknownDatabaseReference, match="without a referenced catalog object"):
        validate_query_references(
            "SELECT health_check", {"catalog": {"columns": []}}
        )


def test_query_reference_validator_rejects_unknown_unqualified_column():
    with pytest.raises(UnknownDatabaseReference, match="Unqualified column"):
        validate_query_references("SELECT secret FROM dbo.Orders", _snapshot())


def test_query_reference_validator_does_not_allow_system_shipped_objects():
    snapshot = _snapshot()
    snapshot["catalog"]["objects"].append({
        "schema_name": "sys", "name": "sysobjects",
        "type": "U", "type_desc": "USER_TABLE", "is_ms_shipped": True,
    })
    snapshot["catalog"]["columns"].append({
        "schema_name": "sys", "object_name": "sysobjects", "column_name": "id",
    })

    with pytest.raises(UnknownDatabaseReference, match="not present"):
        validate_query_references("SELECT id FROM sys.sysobjects", snapshot)


def test_query_reference_validator_fails_closed_when_view_columns_are_missing():
    snapshot = _snapshot()
    snapshot["catalog"]["columns"] = [
        item for item in snapshot["catalog"]["columns"]
        if item["object_name"] != "vw_orders"
    ]

    with pytest.raises(UnknownDatabaseReference, match="Column is not present"):
        validate_query_references(
            "SELECT v.order_id FROM reporting.vw_orders AS v", snapshot
        )


def test_query_reference_validator_checks_cte_output_columns():
    sql = """
        WITH order_cte AS (SELECT id FROM dbo.Orders)
        SELECT order_cte.secret FROM order_cte
    """

    with pytest.raises(UnknownDatabaseReference, match="derived query output"):
        validate_query_references(sql, _snapshot())


def test_query_reference_validator_accepts_derived_table_projected_columns():
    sql = """
        SELECT x.id
        FROM (SELECT id FROM dbo.Orders) AS x
    """

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_allows_order_by_projection_alias():
    sql = "SELECT id AS display_id FROM dbo.Orders ORDER BY display_id"

    assert validate_query_references(sql, _snapshot()) == sql


def test_query_reference_validator_rejects_unqualified_catalogued_scalar_function():
    snapshot = _snapshot()
    snapshot["catalog"]["objects"].append({
        "schema_name": "dbo",
        "name": "CalculateMargin",
        "type": "FN",
        "type_desc": "SQL_SCALAR_FUNCTION",
    })

    with pytest.raises(UnknownDatabaseReference, match="user-defined SQL functions"):
        validate_query_references(
            "SELECT CalculateMargin(total) AS margin FROM dbo.Orders",
            snapshot,
        )
