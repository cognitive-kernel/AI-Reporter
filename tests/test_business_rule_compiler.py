import pytest

from app.analysis.business_rule_compiler import (
    BusinessRuleCompileError,
    compile_business_rule,
)


COLUMNS = {
    "UnitPrice": "decimal",
    "Quantity": "int",
    "Status": "nvarchar",
    "EffectiveAt": "datetime2",
}
OBJECTS = [{"schema_name": "dbo", "name": "OrderLine", "type": "U"}]


def _definition(**overrides):
    definition = {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {
            "op": "multiply",
            "left": {"op": "column", "name": "UnitPrice"},
            "right": {"op": "column", "name": "Quantity"},
        },
        "conditions": [{
            "op": "eq",
            "left": {"op": "column", "name": "Status"},
            "right": "Approved",
        }],
        "unit": {"code": "item"},
        "currency": {"code": "USD"},
        "scale": "1",
    }
    definition.update(overrides)
    return definition


def test_compiler_generates_catalog_bound_measure_and_parameterized_filter():
    compiled = compile_business_rule(
        _definition(), COLUMNS, catalog_objects=OBJECTS
    )

    assert compiled["table_sql"] == "[dbo].[OrderLine]"
    assert compiled["measure_sql"] == "[UnitPrice] * [Quantity]"
    assert compiled["where_sql"] == "[Status] = ?"
    assert compiled["parameters"] == ["Approved"]
    assert compiled["compiled_fragments_ready"] is True
    assert compiled["execution_ready"] is False
    assert compiled["business_meaning_validated"] is False


def test_compiler_combines_conditions_and_status_with_ordered_parameters():
    definition = _definition(
        conditions=[
            {"op": "eq", "left": {"op": "column", "name": "Status"},
             "right": "Approved"},
            {"op": "gte", "left": {"op": "column", "name": "Quantity"},
             "right": 2},
        ],
        status={"column": "Status", "included_values": ["Approved", "Posted"]},
    )

    compiled = compile_business_rule(definition, COLUMNS)

    assert compiled["parameters"] == ["Approved", "Approved", "Posted"]
    assert "[Status] = ?" in compiled["where_sql"]
    assert "[Quantity] >= 2" in compiled["where_sql"]
    assert "[Status] IN (?, ?)" in compiled["where_sql"]


def test_compiler_requires_explicit_effective_date_range_and_timezone():
    definition = _definition(
        effective_date={"column": "EffectiveAt", "timezone": "UTC"}
    )

    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_effective_date_range_required",
    ):
        compile_business_rule(definition, COLUMNS)

    compiled = compile_business_rule(
        definition, COLUMNS, effective_date_range=("2026-01-01", "2027-01-01")
    )
    assert compiled["parameters"] == [
        "Approved", "2026-01-01", "2027-01-01"
    ]
    assert "[EffectiveAt] >= ?" in compiled["where_sql"]
    assert "[EffectiveAt] < ?" in compiled["where_sql"]


def test_compiler_rejects_unspecified_unit_or_currency():
    with pytest.raises(BusinessRuleCompileError, match="business_rule_unit_unverified"):
        compile_business_rule(_definition(unit={"code": "unspecified"}), COLUMNS)

    with pytest.raises(
        BusinessRuleCompileError, match="business_rule_currency_unverified"
    ):
        compile_business_rule(
            _definition(currency={"code": "unknown"}), COLUMNS
        )


def test_compiler_rejects_non_table_catalog_scope():
    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_scope_not_a_unique_catalog_table",
    ):
        compile_business_rule(
            _definition(), COLUMNS,
            catalog_objects=[
                {"schema_name": "dbo", "name": "OrderLine", "type": "V"},
            ],
        )


def test_compiler_rejects_effective_date_without_temporal_timezone_evidence():
    definition = _definition(
        effective_date={"column": "EffectiveAt", "timezone": "unspecified"}
    )

    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_effective_date_timezone_unverified",
    ):
        compile_business_rule(
            definition, COLUMNS,
            effective_date_range=("2026-01-01", "2027-01-01"),
        )



@pytest.mark.parametrize("date_range", [
    ("2026-02-01", "2026-01-01"),
    ("2026-01-01T00:00:00Z", "2026-02-01T00:00:00"),
    ("not-a-date", "2027-01-01"),
])
def test_compiler_rejects_invalid_or_non_increasing_effective_date_ranges(date_range):
    definition = _definition(
        effective_date={"column": "EffectiveAt", "timezone": "UTC"}
    )

    with pytest.raises(BusinessRuleCompileError):
        compile_business_rule(
            definition, COLUMNS, effective_date_range=date_range
        )



def test_query_conformance_requires_exact_measure_and_compiled_filter():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OrderLine WHERE Status = ?"
    )

    result = validate_query_uses_business_rule(sql, ["Approved"], compiled)

    assert result["valid"] is True
    assert result["measure_validated"] is True
    assert result["required_filters_validated"] is True


@pytest.mark.parametrize("sql,parameters,reason", [
    (
        "SELECT SUM(UnitPrice) AS Total FROM dbo.OrderLine WHERE Status = ?",
        ["Approved"], "measure_mismatch",
    ),
    (
        "SELECT SUM(UnitPrice * Quantity) AS Total FROM dbo.OrderLine",
        [], "required_filter_missing",
    ),
    (
        "SELECT SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OrderLine WHERE Status = ?",
        ["Rejected"], "required_filter_mismatch",
    ),
    (
        "SELECT SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OtherTable WHERE Status = ?",
        ["Approved"], "scope_mismatch",
    ),
])
def test_query_conformance_rejects_rule_drift(sql, parameters, reason):
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)

    with pytest.raises(BusinessRuleCompileError, match=reason):
        validate_query_uses_business_rule(sql, parameters, compiled)



def test_query_conformance_requires_rule_measure_inside_aggregate_when_aggregating():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(Quantity) AS Total, UnitPrice * Quantity AS LineValue "
        "FROM dbo.OrderLine WHERE Status = ?"
    )

    with pytest.raises(
        BusinessRuleCompileError, match="business_rule_query_measure_mismatch"
    ):
        validate_query_uses_business_rule(sql, ["Approved"], compiled)



def test_compiler_deduplicates_same_catalog_object_across_metadata_views():
    compiled = compile_business_rule(
        _definition(), COLUMNS, catalog_objects=[
            {"schema_name": "dbo", "name": "OrderLine", "type_desc": "USER_TABLE"},
            {"schema_name": "dbo", "name": "OrderLine", "type": "U"},
        ],
    )

    assert compiled["scope"] == {"schema": "dbo", "table": "OrderLine"}



def test_query_conformance_binds_placeholders_in_source_order():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT ? AS Requested, SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OrderLine WHERE Status = ?"
    )

    result = validate_query_uses_business_rule(
        sql, [7, "Approved"], compiled
    )

    assert result["valid"] is True



def test_measure_scope_relevance_can_be_checked_before_required_filters():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    result = validate_query_uses_business_rule(
        "SELECT SUM(UnitPrice * Quantity) AS Total FROM dbo.OrderLine",
        [],
        compiled,
        require_filters=False,
    )

    assert result["valid"] is True
    assert result["measure_validated"] is True
    assert result["required_filters_validated"] is False


def test_query_conformance_accepts_measure_qualified_by_scope_table_alias():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(ol.UnitPrice * ol.Quantity) AS Total "
        "FROM dbo.OrderLine AS ol WHERE ol.Status = ?"
    )

    result = validate_query_uses_business_rule(sql, ["Approved"], compiled)

    assert result["valid"] is True
    assert result["required_filters_validated"] is True


def test_query_conformance_rejects_same_named_measure_from_joined_table():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(ph.UnitPrice * ph.Quantity) AS Total "
        "FROM dbo.OrderLine AS ol "
        "JOIN dbo.PriceHistory AS ph ON ph.OrderLineId = ol.Id "
        "WHERE ol.Status = ?"
    )

    with pytest.raises(
        BusinessRuleCompileError, match="business_rule_query_measure_mismatch"
    ):
        validate_query_uses_business_rule(sql, ["Approved"], compiled)


def test_query_conformance_rejects_unqualified_measure_columns_when_joined():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(UnitPrice * Quantity) AS Total "
        "FROM dbo.OrderLine AS ol "
        "JOIN dbo.PriceHistory AS ph ON ph.OrderLineId = ol.Id "
        "WHERE ol.Status = ?"
    )

    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_query_unqualified_measure_with_join",
    ):
        validate_query_uses_business_rule(sql, ["Approved"], compiled)


def test_query_conformance_rejects_unqualified_required_filter_columns_when_joined():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(ol.UnitPrice * ol.Quantity) AS Total "
        "FROM dbo.OrderLine AS ol "
        "JOIN dbo.PriceHistory AS ph ON ph.OrderLineId = ol.Id "
        "WHERE Status = ?"
    )

    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_query_unqualified_filter_with_join",
    ):
        validate_query_uses_business_rule(sql, ["Approved"], compiled)


def test_query_conformance_rejects_ambiguous_table_alias_lineage():
    from app.analysis.business_rule_compiler import validate_query_uses_business_rule

    compiled = compile_business_rule(_definition(), COLUMNS)
    sql = (
        "SELECT SUM(ph.UnitPrice * ph.Quantity) AS Total "
        "FROM dbo.OrderLine AS ph "
        "JOIN dbo.PriceHistory AS OrderLine ON OrderLine.OrderLineId = ph.Id "
        "WHERE ph.Status = ?"
    )

    with pytest.raises(
        BusinessRuleCompileError,
        match="business_rule_query_table_alias_is_ambiguous",
    ):
        validate_query_uses_business_rule(sql, ["Approved"], compiled)
