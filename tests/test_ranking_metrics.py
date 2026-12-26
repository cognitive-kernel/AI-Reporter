from app.evaluation.metrics import mean_reciprocal_rank, recall_at_k, reciprocal_rank


def test_recall_at_k_measures_expected_schema_roles():
    assert recall_at_k(["invoice", "customer"], ["order", "invoice"], 2) == 0.5


def test_reciprocal_rank_uses_first_relevant_result():
    assert reciprocal_rank(["customer"], ["invoice", "customer", "order"]) == 0.5


def test_empty_expected_set_is_not_penalized():
    assert recall_at_k([], [], 5) == 1.0


def test_mean_reciprocal_rank_averages_cases():
    rows = [
        {"expected": ["a"], "retrieved": ["a"]},
        {"expected": ["b"], "retrieved": ["x", "b"]},
    ]
    assert mean_reciprocal_rank(rows) == 0.75

def test_retrieval_ab_score_reports_recall_and_missing_predictions():
    from scripts.compare_retrieval import score

    cases = [
        {"id": "fa-1", "expected_table_roles": ["invoice", "customer"]},
        {"id": "en-1", "expected_table_roles": ["order"]},
    ]
    report = score(
        [{"id": "fa-1", "retrieved_table_roles": ["invoice", "order"]}],
        cases,
        2,
    )
    assert report["evaluated"] == 2
    assert report["missing_predictions"] == ["en-1"]
    assert report["recall_at_k"] == 0.25
