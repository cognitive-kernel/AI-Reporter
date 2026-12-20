import json
from types import SimpleNamespace

from app.hardware import detect


def test_video_controllers_normalizes_single_gpu_name(monkeypatch):
    monkeypatch.setattr(detect.os, "name", "nt")
    monkeypatch.setattr(
        detect.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps("Intel(R) UHD Graphics 730")),
    )

    assert detect._video_controllers() == [
        {"name": "Intel(R) UHD Graphics 730"}
    ]


def test_video_controllers_normalizes_multiple_gpu_names(monkeypatch):
    monkeypatch.setattr(detect.os, "name", "nt")
    monkeypatch.setattr(
        detect.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout=json.dumps(["Intel(R) UHD Graphics 730", "NVIDIA GeForce RTX"])
        ),
    )

    assert detect._video_controllers() == [
        {"name": "Intel(R) UHD Graphics 730"},
        {"name": "NVIDIA GeForce RTX"},
    ]


def test_detect_hardware_uses_consistent_gpu_list(monkeypatch):
    monkeypatch.setattr(detect, "_gpu_info", lambda: None)
    monkeypatch.setattr(
        detect, "_video_controllers",
        lambda: [{"name": "Intel(R) UHD Graphics 730"}],
    )
    monkeypatch.setattr(detect, "_windows_platform", lambda: "Windows-11")
    monkeypatch.setattr(detect, "_cpu_name", lambda: "Intel Core i5-12400")

    result = detect.detect_hardware()

    assert result["gpu"] == [{"name": "Intel(R) UHD Graphics 730"}]
    assert result["cpu_name"] == "Intel Core i5-12400"
