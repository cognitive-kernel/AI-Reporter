param([int]$Port = 8765)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $ProjectRoot "data\ai-reporter-$Port.pid"
if (-not (Test-Path $PidFile)) { Write-Output "PID file not found. The server may already be stopped."; exit 0 }
$ServerPid = 0
[void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ServerPid)
if ($ServerPid -gt 0) {
    $Process = Get-CimInstance Win32_Process -Filter "ProcessId = $ServerPid" -ErrorAction SilentlyContinue
    if ($Process -and $Process.CommandLine -match "uvicorn app\.main:app" -and $Process.CommandLine -match "--port\s+$Port") {
        Stop-Process -Id $ServerPid -Force
        Write-Output "AI-Reporter stopped. PID=$ServerPid"
    } else { Write-Output "The recorded PID is no longer the AI-Reporter process." }
}
Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
