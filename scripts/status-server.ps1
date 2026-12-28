param([int]$Port = 8765)
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $ProjectRoot "data\ai-reporter-$Port.pid"
$ServerPid = 0
if (Test-Path $PidFile) { [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ServerPid) }
if ($ServerPid -gt 0 -and (Get-Process -Id $ServerPid -ErrorAction SilentlyContinue)) {
    try {
        $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 3
        Write-Output "RUNNING PID=$ServerPid URL=http://127.0.0.1:$Port"
        $Health | ConvertTo-Json -Depth 5
    } catch { Write-Output "PROCESS_RUNNING_BUT_HEALTHCHECK_FAILED PID=$ServerPid"; exit 2 }
} else { Write-Output "STOPPED Port=$Port"; exit 1 }
