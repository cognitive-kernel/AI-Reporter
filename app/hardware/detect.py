import os
import platform
import shutil
import subprocess


def _gpu_info():
    executable = shutil.which("nvidia-smi")
    if not executable:
        return None
    try:
        result = subprocess.run([executable, "--query-gpu=name,memory.total,memory.free",
            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3, check=True)
        devices = []
        for line in result.stdout.splitlines():
            parts = [part.strip() for part in line.split(",")]
            if len(parts) == 3:
                try:
                    devices.append({"name": parts[0], "memory_total_mb": int(parts[1]),
                                    "memory_free_mb": int(parts[2])})
                except ValueError:
                    continue
        return devices or None
    except (OSError, subprocess.SubprocessError):
        return None


def _odbc_drivers():
    try:
        import pyodbc
        return pyodbc.drivers()
    except ImportError:
        return []


def detect_hardware():
    try:
        import psutil
        memory = psutil.virtual_memory()
        total, available = round(memory.total / 1024**3, 2), round(memory.available / 1024**3, 2)
        cpu_count = psutil.cpu_count(logical=True)
    except ImportError:
        total = available = None
        cpu_count = os.cpu_count()
    gpu = _gpu_info()
    return {"platform": platform.platform(), "architecture": platform.machine(),
            "python": platform.python_version(), "cpu_count": cpu_count,
            "ram_total_gb": total, "ram_available_gb": available,
            "gpu": gpu, "odbc_drivers": _odbc_drivers()}


def recommend_model(models, ram_available_gb, gpu=None):
    if not isinstance(ram_available_gb, (int, float)) or ram_available_gb <= 0:
        return None
    available_vram = None
    if gpu:
        values = [item.get("memory_free_mb") for item in gpu
                  if isinstance(item, dict) and isinstance(item.get("memory_free_mb"), int)]
        available_vram = max(values) / 1024 if values else None
    budget_gb = max(0.5, (available_vram if available_vram else ram_available_gb) * 0.55)
    candidates = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("name"), str):
            continue
        size = model.get("size")
        if not isinstance(size, (int, float)) or size <= 0:
            continue
        if size / 1024**3 <= budget_gb:
            candidates.append(model)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item["size"], item["name"]))
    return candidates[0]["name"]
