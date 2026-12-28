param([int]$Port = 8765)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Supervisor = Join-Path $PSScriptRoot "run-server-supervisor.ps1"
$PowerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$TaskName = "AI-Reporter-$Port"
$UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

if (-not (Test-Path (Join-Path $ProjectRoot ".venv\Scripts\python.exe"))) {
    throw "Python environment not found. Create .venv and install project dependencies first."
}

$Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $Supervisor + '" -Port ' + $Port
$Action = New-ScheduledTaskAction -Execute $PowerShell -Argument $Arguments -WorkingDirectory $ProjectRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $UserId
$Principal = New-ScheduledTaskPrincipal -UserId $UserId -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "Starts and supervises the local AI-Reporter server for the signed-in user." -Force | Out-Null

$PidFile = Join-Path $ProjectRoot "data\ai-reporter-$Port.pid"
$ExistingPid = 0
if (Test-Path $PidFile) {
    [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ExistingPid)
}
$Existing = if ($ExistingPid -gt 0) {
    Get-CimInstance Win32_Process -Filter "ProcessId = $ExistingPid" -ErrorAction SilentlyContinue
} else { $null }

if (-not ($Existing -and $Existing.CommandLine -match "run-server-supervisor\.ps1")) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Output "Scheduled task $TaskName installed and started for $UserId."
} else {
    Write-Output "Scheduled task $TaskName installed. The existing supervisor is already running; the task will start it at the next logon."
}
Write-Output "It starts at user logon and restarts the server process after unexpected exits."
Write-Output "Remove with: Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false"
