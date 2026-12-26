# Task Scheduler API entrypoint. The Worker has its own independent scheduled task.
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $PythonCommand = Get-Command python.exe -ErrorAction Stop
    $Python = $PythonCommand.Source
}

$LogDirectory = Join-Path $ProjectRoot "data\logs"
New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
$ApiLog = Join-Path $LogDirectory "api.log"

$env:AI_REPORTER_DISABLE_SCAN_WORKER = "1"
"[$(Get-Date -Format o)] Starting AI-Reporter API." | Out-File -FilePath $ApiLog -Append -Encoding utf8
& $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8765 *>> $ApiLog
$ExitCode = $LASTEXITCODE
"[$(Get-Date -Format o)] AI-Reporter API exited with code $ExitCode." | Out-File -FilePath $ApiLog -Append -Encoding utf8
exit $ExitCode
