from app.analysis.semantic_ground_truth import evaluate, score_category


def test_perfect_prediction_has_perfect_scores():
    result = score_category(["a", "b"], ["a", "b"])
    assert result["precision"] == 1.0
    assert result["recall"] == 1.0
    assert result["f1"] == 1.0
    assert result["error_rate"] == 0.0
    assert result["exact_match"] is True


def test_false_positive_and_false_negative_are_counted():
    result = score_category(["a", "b"], ["a", "c"])
    assert result["true_positive"] == 1
    assert result["false_positive"] == 1
    assert result["false_negative"] == 1
    assert result["precision"] == 0.5
    assert result["recall"] == 0.5
    assert result["f1"] == 0.5
    assert result["error_rate"] == 0.6667


def test_evaluate_scores_each_ground_truth_category():
    expected = {
        "benchmark_id": "test",
        "categories": {"table_concepts": ["a", "b"], "data_relationships": ["x"]},
    }
    predictions = {
        "categories": {"table_concepts": ["a", "b"], "data_relationships": ["x", "y"]},
    }
    report = evaluate(expected, predictions)
    assert report["categories"]["table_concepts"]["f1"] == 1.0
    assert report["categories"]["data_relationships"]["false_positive"] == 1
    assert report["overall"]["true_positive"] == 3
    assert report["overall"]["false_positive"] == 1
