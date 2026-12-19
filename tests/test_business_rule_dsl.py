import pytest

from app.analysis.business_rule_dsl import (
    BusinessRuleDslError,
    validate_business_rule_dsl,
)


def _definition():
    return {
        "dsl_version": 1,
        "scope": {"schema": "dbo", "table": "OrderLine"},
        "measure": {
            "op": "case",
            "branches": [{
                "when": {"op": "and", "items": [
                    {"op": "gte", "left": {"op": "column", "name": "Quantity"}, "right": 1},
                    {"op": "eq", "left": {"op": "column", "name": "Status"}, "right": "Approved"},
                ]},
                "then": {"op": "multiply",
                         "left": {"op": "column", "name": "UnitPrice"},
                         "right": {"op": "column", "name": "Quantity"}},
            }],
            "else": {"op": "number", "value": 0},
        },
        "conditions": [
            {"op": "ne", "left": {"op": "column", "name": "IsDeleted"}, "right": 1},
        ],
        "effective_date": {"column": "EffectiveAt", "timezone": "UTC"},
        "status": {"column": "Status", "included_values": ["Approved"]},
        "unit": {"code": "item"},
        "currency": {"code": "USD", "conversion_policy": "none"},
        "scale": "1",
    }


def _columns():
    return {
        "Quantity": "int",
        "Status": "nvarchar",
        "UnitPrice": "decimal",
        "IsDeleted": "bit",
        "EffectiveAt": "datetime2",
    }


def test_validates_multi_criteria_measure_and_keeps_business_meaning_unverified():
    result = validate_business_rule_dsl(_definition(), _columns())
    assert result["method"] == "catalog_bound_business_rule_dsl_v1"
    assert result["scope"] == {"schema": "dbo", "table": "OrderLine"}
    assert result["status"]["included_values"] == ["Approved"]
    assert result["effective_date"]["interval"] == "half_open"
    assert result["business_meaning_validated"] is False
    assert result["execution_ready"] is False


@pytest.mark.parametrize("column", ["Missing", "Status; DROP TABLE X", ""])
def test_rejects_unknown_or_unsafe_column_names(column):
    definition = _definition()
    definition["measure"] = {"op": "column", "name": column}
    with pytest.raises(BusinessRuleDslError):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_non_temporal_effective_date_column():
    definition = _definition()
    definition["effective_date"]["column"] = "Quantity"
    with pytest.raises(BusinessRuleDslError, match="not_temporal"):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_non_text_status_column():
    definition = _definition()
    definition["status"]["column"] = "Quantity"
    with pytest.raises(BusinessRuleDslError, match="not_text"):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_currency_conversion_until_explicit_conversion_engine_exists():
    definition = _definition()
    definition["currency"]["conversion_policy"] = "latest_rate"
    with pytest.raises(BusinessRuleDslError, match="conversion_not_supported"):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_unbounded_or_unsupported_dsl_constructs():
    definition = _definition()
    definition["measure"] = {"op": "sql", "value": "SUM(Amount)"}
    with pytest.raises(BusinessRuleDslError):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_unknown_dsl_version():
    definition = _definition()
    definition["dsl_version"] = 2
    with pytest.raises(BusinessRuleDslError, match="version_unsupported"):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_non_finite_numeric_literals():
    for value in (float("nan"), float("inf"), float("-inf")):
        definition = _definition()
        definition["measure"] = {"op": "number", "value": value}
        with pytest.raises(BusinessRuleDslError, match="numeric_literal"):
            validate_business_rule_dsl(definition, _columns())


def test_node_budget_is_shared_across_measure_and_all_conditions():
    definition = _definition()
    # 32 conditions are individually within MAX_CONDITIONS, but together
    # with the measure they must exceed the shared MAX_NODES budget.
    definition["conditions"] = [
        {"op": "and", "items": [
            {"op": "eq", "left": {"op": "column", "name": "Quantity"}, "right": index},
            {"op": "eq", "left": {"op": "column", "name": "IsDeleted"}, "right": 0},
        ]}
        for index in range(32)
    ]
    with pytest.raises(BusinessRuleDslError, match="complexity_limit"):
        validate_business_rule_dsl(definition, _columns())


def test_rejects_non_finite_scale_and_empty_unit_currency_codes():
    for field, value in (("scale", float("inf")), ("unit", {"code": "  "}),
                         ("currency", {"code": "  "})):
        definition = _definition()
        definition[field] = value
        with pytest.raises(BusinessRuleDslError):
            validate_business_rule_dsl(definition, _columns())


def test_normalized_business_rule_definition_can_be_revalidated():
    first = validate_business_rule_dsl(_definition(), _columns())
    second = validate_business_rule_dsl(first, _columns())

    assert second["scope"] == first["scope"]
    assert second["conditions"] == first["conditions"]
    assert second["measure"] == first["measure"]
    assert second["execution_ready"] is False
