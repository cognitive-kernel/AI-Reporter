from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def test_windows_launcher_installs_and_verifies_persistent_tasks():
    launcher = (SCRIPTS / "start_windows.ps1").read_text(encoding="utf-8")
    installer = (SCRIPTS / "install_windows_tasks.ps1").read_text(encoding="utf-8")

    assert "install_windows_tasks.ps1" in launcher
    assert "http://127.0.0.1:8765/health/live" in launcher
    assert "AI-Reporter-API" in launcher
    assert ".State" in launcher
    assert '$ApiState -ne "Running"' in launcher
    assert '$WorkerState -ne "Running"' in launcher

    assert "while ($true)" in launcher
    assert "Closing it does not stop API or scans" in launcher
    assert "Start-ScheduledTask -TaskName $TaskName" in launcher
    assert "function Test-WorkerLockHeld" in launcher
    assert "app.jobs.worker_lock import WorkerLock" in launcher
    assert "(Test-WorkerLockHeld)" in launcher
    assert "AI-Reporter-Scan-Worker" in installer
    assert "RestartCount 999" in installer
    assert "ExecutionTimeLimit ([TimeSpan]::Zero)" in installer
    assert "-DontStopOnIdleEnd" in installer
    assert '-m scripts.run_api_task' in installer
    assert '-m scripts.run_worker_task' in installer
    assert "The project virtual environment is missing" in installer
    assert "Never stop or unregister an existing task" in installer
    assert installer.count("Set-ScheduledTask -TaskName") == 2
    assert "-Force" not in installer
    assert all("-Description" not in line for line in installer.splitlines() if line.startswith("Set-ScheduledTask"))
    assert "-Action $WorkerAction" in installer
    assert "-Action $ApiAction" in installer
    assert "Stop-ScheduledTask" not in installer
    assert "Unregister-ScheduledTask" not in installer


def test_windows_api_task_runs_in_python_process_and_captures_logs():
    api_task = (SCRIPTS / "run_api_task.py").read_text(encoding="utf-8")
    compatibility_task = (SCRIPTS / "run_api_task.ps1").read_text(encoding="utf-8")

    assert "uvicorn.run(" in api_task
    assert "redirect_stdout(log)" in api_task
    assert "redirect_stderr(log)" in api_task
    assert 'os.environ["AI_REPORTER_DISABLE_SCAN_WORKER"] = "1"' in api_task
    assert "scripts.run_api_task" in compatibility_task


def test_windows_worker_task_restarts_after_worker_process_exit():
    supervisor = (SCRIPTS / "run_worker_task.py").read_text(encoding="utf-8")

    assert '"-m", "app.worker"' in supervisor
    assert "subprocess.run(" in supervisor
    assert "while True:" in supervisor
    assert "time.sleep(15)" in supervisor
    assert "worker-supervisor.log" in supervisor


def test_windows_api_task_restarts_after_uvicorn_exit():
    api_task = (SCRIPTS / "run_api_task.py").read_text(encoding="utf-8")

    assert "while True:" in api_task
    assert "uvicorn.run(" in api_task
    assert "time.sleep(restart_delay)" in api_task
    assert "restarting in" in api_task

