"""Deterministic evaluation metrics for database-discovery hypotheses."""


def evaluate_prediction_sets(predicted, expected):
    """Compare hashable prediction and ground-truth sets.

    Undefined precision/recall denominators are returned as None rather than
    silently treating an empty prediction or empty truth set as perfect.
    """
    predicted_set = set(predicted or ())
    expected_set = set(expected or ())
    true_positive = len(predicted_set & expected_set)
    false_positive = len(predicted_set - expected_set)
    false_negative = len(expected_set - predicted_set)
    precision = (
        true_positive / len(predicted_set) if predicted_set else None
    )
    recall = (
        true_positive / len(expected_set) if expected_set else None
    )
    f1 = (
        2 * true_positive / (2 * true_positive + false_positive + false_negative)
        if (2 * true_positive + false_positive + false_negative) else None
    )
    return {
        "true_positive_count": true_positive,
        "false_positive_count": false_positive,
        "false_negative_count": false_negative,
        "predicted_count": len(predicted_set),
        "expected_count": len(expected_set),
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def relationship_key(relationship):
    """Return an orientation-independent key for a table-column relationship."""
    relationship = relationship if isinstance(relationship, dict) else {}
    left = relationship.get("from_table") or {}
    right = relationship.get("to_table") or {}
    left_key = (str(relationship.get("from_table_id") or ""),
                str(left.get("column") or ""))
    right_key = (str(relationship.get("to_table_id") or ""),
                 str(right.get("column") or ""))
    if not all(left_key) or not all(right_key):
        raise ValueError("Relationship ground truth requires both table and column identities")
    return tuple(sorted((left_key, right_key)))


def evaluate_relationship_candidates(predicted, expected):
    """Evaluate inferred relationship candidates against labeled relationships."""
    return evaluate_prediction_sets(
        (relationship_key(item) for item in predicted or ()),
        (relationship_key(item) for item in expected or ()),
    )
