import os
import platform
import shutil
import subprocess
import json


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



def _windows_platform():
    if os.name != "nt":
        return platform.platform()
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        ) as key:
            build, _ = winreg.QueryValueEx(key, "CurrentBuildNumber")
            display_version = None
            try:
                display_version, _ = winreg.QueryValueEx(key, "DisplayVersion")
            except OSError:
                pass
        major_version = "11" if int(build) >= 22000 else "10"
        version = platform.version()
        suffix = f" {display_version}" if display_version else ""
        return f"Windows-{major_version}-{version}{suffix}"
    except (OSError, ValueError, ImportError):
        return platform.platform()


def _cpu_name():
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if value:
                    return str(value).strip()
        except (OSError, ImportError):
            pass
    return platform.processor() or None


def _video_controllers():
    if os.name != "nt":
        return None
    command = (
        "Get-CimInstance Win32_VideoController | "
        "Select-Object -ExpandProperty Name | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, timeout=8, check=True,
        )
        names = json.loads(result.stdout.strip() or "null")
        if isinstance(names, str):
            names = [names]
        if isinstance(names, list):
            devices = [{"name": str(name).strip()} for name in names if name]
            return devices or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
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
    gpu = _gpu_info() or _video_controllers()
    return {"platform": _windows_platform(), "architecture": platform.machine(),
            "python": platform.python_version(), "cpu_name": _cpu_name(),
            "cpu_count": cpu_count,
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
