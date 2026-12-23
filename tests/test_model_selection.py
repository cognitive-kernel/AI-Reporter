from app.hardware import recommend_model
from app.llm.model_selection import select_model_by_quality


def test_selects_small_installed_model_that_fits_available_ram():
    models = [{"name": "large", "size": 20 * 1024**3}, {"name": "small", "size": 2 * 1024**3}]
    assert recommend_model(models, 8) == "small"


def test_no_model_when_none_fit():
    assert recommend_model([{"name": "large", "size": 20 * 1024**3}], 4) is None


def test_no_recommendation_without_memory_information():
    assert recommend_model([{"name": "model", "size": 2 * 1024**3}], None) is None


def test_empty_model_list():
    assert recommend_model([], 8) is None


def test_quality_selection_uses_measured_score_within_available_ram():
    installed = [
        {"name": "qwen3:4b"}, {"name": "gemma4:12b"}, {"name": "qwen2.5:7b"},
    ]
    profiles = {
        "qwen3:4b": {"quality_score": 0.78, "required_ram_gb": 3.0},
        "gemma4:12b": {"quality_score": 0.95, "required_ram_gb": 12.0},
        "qwen2.5:7b": {"quality_score": 0.84, "required_ram_gb": 7.0},
    }
    assert select_model_by_quality(installed, profiles, 8.0, "qwen3:4b") == "qwen2.5:7b"


def test_quality_selection_ignores_invalid_and_uninstalled_profiles():
    installed = [{"name": "qwen3:4b"}]
    profiles = {
        "qwen3:4b": {"quality_score": float("nan"), "required_ram_gb": 3.0},
        "not-installed": {"quality_score": 1.0, "required_ram_gb": 1.0},
    }
    assert select_model_by_quality(installed, profiles, 8.0, "qwen3:4b") == "qwen3:4b"


def test_quality_selection_falls_back_when_profile_payload_is_not_a_mapping():
    installed = [{"name": "qwen3:4b"}]
    assert select_model_by_quality(installed, ["invalid"], 8.0, "qwen3:4b") == "qwen3:4b"

def test_quality_selection_aggregates_measured_task_scores():
    installed = [{"name": "balanced"}, {"name": "specialist"}]
    profiles = {
        "balanced": {
            "quality_score": 0.8,
            "task_scores": {
                "question_planning": 0.8,
                "sql_planning": 0.8,
                "answer_validation": 0.8,
            },
            "required_ram_gb": 4,
        },
        "specialist": {
            "quality_score": 0.9,
            "task_scores": {
                "question_planning": 1.0,
                "sql_planning": 0.9,
                "answer_validation": 0.2,
            },
            "required_ram_gb": 4,
        },
    }
    assert select_model_by_quality(installed, profiles, 8) == "balanced"

def test_model_selection_requires_measured_quality_or_saved_preference():
    installed = [{"name": "small"}, {"name": "large"}]
    assert select_model_by_quality(installed, {}, 16, None) is None

def test_quality_selection_respects_available_vram():
    installed = [{"name": "gpu-model"}]
    profiles = {
        "gpu-model": {
            "quality_score": 0.9,
            "required_ram_gb": 4,
            "required_vram_gb": 8,
        }
    }
    assert select_model_by_quality(installed, profiles, 16, None, 4) is None
    assert select_model_by_quality(installed, profiles, 16, None, 10) == "gpu-model"
    assert select_model_by_quality(installed, profiles, 16, None, None) is None
