import os
import platform

def detect_hardware():
    try:
        import psutil
        memory = psutil.virtual_memory()
        total, available = round(memory.total / 1024**3, 2), round(memory.available / 1024**3, 2)
        cpu_count = psutil.cpu_count(logical=True)
    except ImportError:
        total = available = None
        cpu_count = os.cpu_count()
    return {"platform": platform.platform(), "architecture": platform.machine(),
            "python": platform.python_version(), "cpu_count": cpu_count,
            "ram_total_gb": total, "ram_available_gb": available, "gpu": None,
            "gpu_note": "GPU is not detected; no GPU capability is assumed."}

def recommend_model(models, ram_available_gb):
    candidates = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        size = model.get("size")
        if isinstance(size, (int, float)) and size > 0 and ram_available_gb is not None:
            if size / 1024**3 > max(0.5, ram_available_gb * 0.55):
                continue
        candidates.append(model)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item.get("size") or 0, item["name"]), reverse=True)
    return candidates[0]["name"]
