"""Health and operational telemetry routes."""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.hardware import detect_hardware, recommend_model
from app.llm.model_selection import select_model_by_quality
from app.observability import snapshot as metrics_snapshot

router = APIRouter(tags=["operations"])


@router.get("/api/metrics")
def metrics():
    return metrics_snapshot()


@router.get("/health/live", include_in_schema=False)
def liveness():
    return {"status": "alive"}


@router.get("/health/ready", include_in_schema=False)
def readiness(request: Request):
    status = request.app.state.ollama.health()
    if not status.get("available"):
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "dependency": "ollama"},
        )
    return {"status": "ready", "ollama": True}


@router.get("/api/health")
def health(request: Request):
    saved = request.app.state.preferences.load()
    if saved.get("ollama_base_url"):
        request.app.state.update_ollama(
            saved["ollama_base_url"],
            saved.get(
                "ollama_timeout_seconds",
                request.app.state.settings.ollama_timeout_seconds,
            ),
        )
    status = request.app.state.ollama.health()
    hardware = detect_hardware()
    models = status.get("models", [])
    recommended = recommend_model(
        models, hardware.get("ram_available_gb"), hardware.get("gpu")
    )
    selected = saved.get("model")
    try:
        quality_profiles = json.loads(
            request.app.state.settings.llm_model_quality_profiles_json
        )
    except (TypeError, ValueError):
        quality_profiles = {}
    gpu_memory = [
        item.get("memory_free_mb") for item in (hardware.get("gpu") or [])
        if isinstance(item, dict) and isinstance(item.get("memory_free_mb"), (int, float))
    ]
    available_vram_gb = max(gpu_memory) / 1024 if gpu_memory else None
    quality_recommendation = select_model_by_quality(
        models, quality_profiles, hardware.get("ram_available_gb"), None,
        available_vram_gb=available_vram_gb,
    )
    installed = {
        item.get("name") for item in models if isinstance(item, dict)
    }
    return {
        "ollama": status,
        "hardware": hardware,
        "recommended_model": quality_recommendation,
        "hardware_recommended_model": recommended,
        "selected_model": selected if selected in installed else quality_recommendation,
        "model_selection": (
            "saved_preference" if selected in installed
            else "measured_quality" if quality_recommendation
            else "user_choice_required"
        ),
    }
