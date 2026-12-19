"""Fail-closed semantic compatibility assessment for multi-source reports.

Text similarity is only a candidate signal. Cross-source aggregation is permitted
only when every source supplies independently validated semantic descriptors.
This module never aggregates values or treats model-generated labels as facts.
"""

DESCRIPTOR_FIELDS = ("unit", "currency", "scale", "time_grain", "measure_grain")


def _descriptor(dictionary, field):
    value = dictionary.get(field)
    if not isinstance(value, dict):
        return None
    label = str(value.get("value") or "").strip().casefold()
    if not label or value.get("validated") is not True:
        return None
    return label


def reconcile_source_semantics(results):
    """Assess whether successful source results are safe to compare numerically."""
    successful = [
        item for item in (results or [])
        if isinstance(item, dict) and item.get("status") == "success"
    ]
    if len(successful) < 2:
        return {
            "status": "insufficient_sources",
            "aggregation_allowed": False,
            "comparable_source_count": 0,
            "required_source_count": 2,
            "reason": "At least two successful source results are required.",
            "dimensions": {},
        }

    dictionaries = []
    for item in successful:
        result = item.get("result")
        dictionary = result.get("semantic_dictionary") if isinstance(result, dict) else None
        dictionaries.append(dictionary if isinstance(dictionary, dict) else {})

    dimensions = {}
    compatible = True
    for field in DESCRIPTOR_FIELDS:
        values = [_descriptor(item, field) for item in dictionaries]
        present = [value for value in values if value is not None]
        if len(present) != len(successful):
            dimensions[field] = {
                "status": "unverified",
                "validated_source_count": len(present),
                "source_count": len(successful),
            }
            compatible = False
        elif len(set(present)) != 1:
            dimensions[field] = {
                "status": "mismatch",
                "distinct_values": sorted(set(present)),
                "source_count": len(successful),
            }
            compatible = False
        else:
            dimensions[field] = {
                "status": "matched",
                "value": present[0],
                "source_count": len(successful),
            }

    return {
        "status": "compatible" if compatible else "requires_validation",
        "aggregation_allowed": compatible,
        "comparable_source_count": len(successful) if compatible else 0,
        "source_count": len(successful),
        "dimensions": dimensions,
        "reason": (
            "All required semantic descriptors are independently validated and match."
            if compatible else
            "Numeric aggregation is blocked until unit, currency, scale, time grain, "
            "and measure grain are independently validated and consistent in every source."
        ),
        "method": "validated_semantic_descriptor_exact_match_v1",
        "model_claims_are_evidence": False,
    }
