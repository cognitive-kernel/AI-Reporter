"""Choose an installed model using measured task quality and resource limits."""
import math
from typing import Any


def select_model_by_quality(
    installed_models: list[dict[str, Any]],
    quality_profiles: dict[str, dict[str, Any]],
    available_ram_gb: float | None,
    fallback_model: str | None = None,
    available_vram_gb: float | None = None,
) -> str | None:
    """Return the highest-scoring feasible model; never infer quality from size."""
    if not isinstance(quality_profiles, dict):
        quality_profiles = {}
    installed = {
        str(item.get("name")): item
        for item in installed_models
        if isinstance(item, dict) and item.get("name")
    }
    ranked = []
    for name, profile in (quality_profiles or {}).items():
        if name not in installed or not isinstance(profile, dict):
            continue
        try:
            task_scores = profile.get("task_scores")
            if isinstance(task_scores, dict) and task_scores:
                values = [float(value) for value in task_scores.values()]
                if any(not math.isfinite(value) or not 0 <= value <= 1 for value in values):
                    continue
                score = sum(values) / len(values)
            else:
                score = float(profile["quality_score"])
            required_ram = float(profile.get("required_ram_gb", 0))
            required_vram = float(profile.get("required_vram_gb", 0))
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(value) for value in (score, required_ram, required_vram)):
            continue
        if not 0 <= score <= 1 or required_ram < 0 or required_vram < 0:
            continue
        if available_ram_gb is not None and required_ram > float(available_ram_gb):
            continue
        if required_vram > 0 and (
            available_vram_gb is None or required_vram > float(available_vram_gb)
        ):
            continue
        ranked.append((score, -required_ram, name))
    if ranked:
        return max(ranked)[2]
    return fallback_model if fallback_model in installed else None
