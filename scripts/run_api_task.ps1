# Task Scheduler API entrypoint. The Worker has its own independent scheduled task.
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $PythonCommand = Get-Command python.exe -ErrorAction Stop
    $Python = $PythonCommand.Source
}

$env:AI_REPORTER_DISABLE_SCAN_WORKER = "1"
& $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
exit $LASTEXITCODE
