import pytest

from app.analysis.multi_source_reconciliation import reconcile_source_semantics


FIELDS = {
    "unit": "piece",
    "currency": "USD",
    "scale": "1",
    "time_grain": "month",
    "measure_grain": "invoice_line",
}


def _results(overrides=None):
    overrides = overrides or {}
    results = []
    for index in range(2):
        descriptors = {
            key: {"value": value, "validated": True}
            for key, value in FIELDS.items()
        }
        descriptors.update(overrides.get(index, {}))
        results.append({
            "status": "success",
            "result": {"semantic_dictionary": descriptors},
        })
    return results


def test_allows_comparison_only_when_all_validated_descriptors_match():
    result = reconcile_source_semantics(_results())

    assert result["status"] == "compatible"
    assert result["aggregation_allowed"] is True
    assert result["comparable_source_count"] == 2


@pytest.mark.parametrize("field", list(FIELDS))
def test_blocks_comparison_when_a_descriptor_is_missing_or_unvalidated(field):
    result = reconcile_source_semantics(_results({
        1: {field: {"value": FIELDS[field], "validated": False}}
    }))

    assert result["status"] == "requires_validation"
    assert result["aggregation_allowed"] is False
    assert result["dimensions"][field]["status"] == "unverified"


def test_blocks_comparison_when_validated_units_or_other_descriptors_differ():
    result = reconcile_source_semantics(_results({
        1: {"unit": {"value": "kg", "validated": True}}
    }))

    assert result["aggregation_allowed"] is False
    assert result["dimensions"]["unit"]["status"] == "mismatch"


def test_requires_two_successful_sources():
    result = reconcile_source_semantics([{"status": "success", "result": {}}])

    assert result["status"] == "insufficient_sources"
    assert result["aggregation_allowed"] is False


def test_model_claims_without_validation_never_enable_aggregation():
    results = _results()
    results[0]["result"]["semantic_dictionary"]["currency"]["validated"] = False

    result = reconcile_source_semantics(results)

    assert result["aggregation_allowed"] is False
    assert result["model_claims_are_evidence"] is False
