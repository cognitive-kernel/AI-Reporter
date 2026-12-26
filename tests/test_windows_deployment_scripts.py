from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def test_windows_launcher_installs_and_verifies_persistent_tasks():
    launcher = (SCRIPTS / "start_windows.ps1").read_text(encoding="utf-8")
    installer = (SCRIPTS / "install_windows_tasks.ps1").read_text(encoding="utf-8")

    assert "install_windows_tasks.ps1" in launcher
    assert "http://127.0.0.1:8765/health/live" in launcher
    assert "AI-Reporter-API" in launcher
    assert '.State' in launcher
    assert '$ApiState -ne "Running"' in launcher
    assert '$WorkerState -ne "Running"' in launcher
    assert "AI-Reporter-Scan-Worker" in installer
    assert "RestartCount 999" in installer
    assert "ExecutionTimeLimit ([TimeSpan]::Zero)" in installer


def test_windows_api_task_persists_stdout_and_stderr_to_log():
    api_task = (SCRIPTS / "run_api_task.ps1").read_text(encoding="utf-8")

    assert 'Join-Path $ProjectRoot "data\\logs"' in api_task
    assert '"api.log"' in api_task
    assert "*>> $ApiLog" in api_task
    assert "AI_REPORTER_DISABLE_SCAN_WORKER" in api_task
