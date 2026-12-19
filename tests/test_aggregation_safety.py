import pytest

from app.analysis.aggregation_safety import (
    UnsafeAggregateJoin,
    validate_aggregate_join_safety,
)


def _snapshot(**overrides):
    catalog = {
        "foreign_keys": [{
            "foreign_key_name": "FK_OrderLine_OrderHeader",
            "parent_schema": "dbo",
            "parent_table": "OrderLine",
            "parent_column": "OrderId",
            "referenced_schema": "dbo",
            "referenced_table": "OrderHeader",
            "referenced_column": "Id",
            "is_disabled": False,
            "is_not_trusted": False,
        }],
    }
    catalog.update(overrides)
    return {"catalog": catalog}


def test_blocks_sum_of_header_measure_after_one_to_many_detail_join():
    sql = (
        "SELECT SUM(h.TotalAmount) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )

    with pytest.raises(
        UnsafeAggregateJoin,
        match="parent_side_measure_may_be_multiplied_by_detail_join",
    ):
        validate_aggregate_join_safety(sql, _snapshot())


def test_allows_detail_measure_aggregated_over_trusted_parent_join():
    sql = (
        "SELECT SUM(l.LineAmount) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )

    result = validate_aggregate_join_safety(sql, _snapshot())

    assert result["safe"] is True
    assert result["scope"] == "aggregate_selects_with_joins"


def test_blocks_aggregate_join_without_catalog_cardinality_evidence():
    sql = (
        "SELECT SUM(l.LineAmount) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )

    with pytest.raises(
        UnsafeAggregateJoin, match="aggregate_join_cardinality_unverified"
    ):
        validate_aggregate_join_safety(sql, {"catalog": {"foreign_keys": []}})


def test_blocks_aggregate_join_when_foreign_key_is_not_trusted():
    sql = (
        "SELECT SUM(l.LineAmount) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )
    snapshot = _snapshot()
    snapshot["catalog"]["foreign_keys"][0]["is_not_trusted"] = True

    with pytest.raises(
        UnsafeAggregateJoin, match="aggregate_join_foreign_key_untrusted"
    ):
        validate_aggregate_join_safety(sql, snapshot)


def test_non_aggregate_join_is_not_blocked_by_aggregate_guard():
    sql = (
        "SELECT h.Id, l.LineAmount "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )

    assert validate_aggregate_join_safety(sql, _snapshot())["safe"] is True



def test_blocks_count_star_when_joined_row_grain_is_ambiguous():
    sql = (
        "SELECT COUNT(*) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OrderId = h.Id"
    )

    with pytest.raises(
        UnsafeAggregateJoin, match="aggregate_measure_grain_ambiguous"
    ):
        validate_aggregate_join_safety(sql, _snapshot())



def test_blocks_join_when_predicate_does_not_match_foreign_key_columns():
    sql = (
        "SELECT SUM(l.LineAmount) AS Total "
        "FROM dbo.OrderHeader h "
        "JOIN dbo.OrderLine l ON l.OtherId = h.Id"
    )

    with pytest.raises(
        UnsafeAggregateJoin, match="aggregate_join_cardinality_unverified"
    ):
        validate_aggregate_join_safety(sql, _snapshot())
