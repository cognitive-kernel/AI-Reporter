import pytest

from scripts.build_model_quality_profile import build_profile


def test_model_quality_profile_aggregates_planner_and_sql_tasks():
    profile = build_profile(
        "local-model",
        {
            "dataset_version": "v1",
            "exact_accuracy": 0.9,
            "action_accuracy": 1.0,
            "operation_accuracy": 0.8,
        },
        {
            "dataset_version": "v1",
            "evaluated": 1,
            "missing_predictions": [],
            "sql_feature_recall": 0.8,
            "result_shape_accuracy": 0.9,
            "read_only_select_rate": 1.0,
        },
        required_ram_gb=8,
        required_vram_gb=4,
        retrieval={"dataset_version": "v1", "evaluated": 1, "missing_predictions": [], "recall_at_k": 0.75},
    )["local-model"]
    assert profile["quality_score"] == pytest.approx(0.88125)
    assert profile["task_scores"]["read_only_select_rate"] == 1.0
    assert profile["task_scores"]["catalog_collection_selection"] == 0.9
    assert profile["required_ram_gb"] == 8
    assert profile["required_vram_gb"] == 4
    assert profile["task_scores"]["schema_retrieval_recall_at_k"] == 0.75


def test_model_quality_profile_rejects_mixed_dataset_versions():
    with pytest.raises(ValueError, match="same golden dataset"):
        build_profile(
            "local-model",
            {"dataset_version": "v1", "exact_accuracy": 1, "action_accuracy": 1, "operation_accuracy": 1},
            {"dataset_version": "v2", "sql_feature_recall": 1, "result_shape_accuracy": 1, "read_only_select_rate": 1},
            required_ram_gb=8,
        )
