from pathlib import Path

import scripts.run_api_task as api_task


def test_api_supervisor_survives_uvicorn_system_exit_and_retries(tmp_path, monkeypatch):
    project_root = tmp_path / "project"
    (project_root / "scripts").mkdir(parents=True)
    monkeypatch.setattr(api_task, "__file__", str(project_root / "scripts" / "run_api_task.py"))

    calls = 0

    def fake_uvicorn_run(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SystemExit(3)
        raise KeyboardInterrupt

    monkeypatch.setattr(api_task.uvicorn, "run", fake_uvicorn_run)
    monkeypatch.setattr(api_task.time, "sleep", lambda _seconds: None)

    assert api_task.main() == 0
    assert calls == 2

    log = (project_root / "data" / "logs" / "api.log").read_text(encoding="utf-8")
    assert "API exited with code 3" in log
    assert "restarting in 30s" in log
    assert "interactive stop request" in log
