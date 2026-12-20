import pytest

from app.analysis.evaluation_metrics import (
    evaluate_prediction_sets,
    evaluate_relationship_candidates,
    relationship_key,
)


def test_prediction_metrics_report_precision_recall_and_f1():
    result = evaluate_prediction_sets(
        {"a", "b", "false-positive"},
        {"a", "b", "missed"},
    )

    assert result["true_positive_count"] == 2
    assert result["false_positive_count"] == 1
    assert result["false_negative_count"] == 1
    assert result["precision"] == pytest.approx(2 / 3)
    assert result["recall"] == pytest.approx(2 / 3)
    assert result["f1"] == pytest.approx(2 / 3)


def test_empty_prediction_and_truth_denominators_are_explicit():
    no_predictions = evaluate_prediction_sets(set(), {"expected"})
    no_truth = evaluate_prediction_sets({"unexpected"}, set())
    both_empty = evaluate_prediction_sets(set(), set())

    assert no_predictions["precision"] is None
    assert no_predictions["recall"] == 0.0
    assert no_truth["precision"] == 0.0
    assert no_truth["recall"] is None
    assert both_empty["f1"] is None


def test_relationship_keys_ignore_discovery_orientation():
    left_to_right = {
        "from_table_id": "T1", "to_table_id": "T2",
        "from_table": {"column": "A1"}, "to_table": {"column": "B7"},
    }
    right_to_left = {
        "from_table_id": "T2", "to_table_id": "T1",
        "from_table": {"column": "B7"}, "to_table": {"column": "A1"},
    }

    assert relationship_key(left_to_right) == relationship_key(right_to_left)
    assert evaluate_relationship_candidates(
        [left_to_right], [right_to_left]
    )["precision"] == 1.0


def test_relationship_evaluation_rejects_missing_endpoint_identity():
    with pytest.raises(ValueError):
        relationship_key({"from_table_id": "T1", "to_table": {"column": "B7"}})
