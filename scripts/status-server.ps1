param([int]$Port = 8765)
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $ProjectRoot "data\ai-reporter-$Port.pid"
$ServerPid = 0
if (Test-Path $PidFile) { [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ServerPid) }
if ($ServerPid -gt 0) {
    $Process = Get-CimInstance Win32_Process -Filter "ProcessId = $ServerPid" -ErrorAction SilentlyContinue
    if ($Process -and $Process.CommandLine -match "run-server-supervisor\.ps1") {
        try {
            $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 5
            Write-Output "RUNNING PID=$ServerPid URL=http://127.0.0.1:$Port"
            $Health | ConvertTo-Json -Depth 5
            exit 0
        } catch {
            Write-Output "SUPERVISOR_RUNNING_BUT_SERVER_UNHEALTHY PID=$ServerPid"
            exit 2
        }
    }
}
Write-Output "STOPPED Port=$Port"
exit 1
