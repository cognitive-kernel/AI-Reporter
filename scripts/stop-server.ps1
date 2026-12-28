param([int]$Port = 8765)

$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $ProjectRoot "data"
$PidFile = Join-Path $DataDir "ai-reporter-$Port.pid"
$StopFile = Join-Path $DataDir "ai-reporter-$Port.stop"
$TaskName = "AI-Reporter-$Port"

try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}

$SupervisorPid = 0
if (Test-Path $PidFile) {
    [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$SupervisorPid)
}
if ($SupervisorPid -gt 0) {
    $Supervisor = Get-CimInstance Win32_Process -Filter "ProcessId = $SupervisorPid" -ErrorAction SilentlyContinue
    if ($Supervisor -and $Supervisor.CommandLine -match "run-server-supervisor\.ps1") {
        New-Item -ItemType File -Force -Path $StopFile | Out-Null
        $Children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $SupervisorPid" -ErrorAction SilentlyContinue
        foreach ($Child in $Children) {
            if ($Child.CommandLine -match "uvicorn app\.main:app" -and $Child.CommandLine -match "--port\s+$Port") {
                Stop-Process -Id $Child.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
        Stop-Process -Id $SupervisorPid -Force -ErrorAction SilentlyContinue
        Write-Output "AI-Reporter supervisor stopped. PID=$SupervisorPid"
    } else {
        Write-Output "The recorded PID is no longer the AI-Reporter supervisor."
    }
}
Remove-Item $PidFile, $StopFile -Force -ErrorAction SilentlyContinue
