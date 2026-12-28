param([int]$Port = 8765)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Supervisor = Join-Path $PSScriptRoot "run-server-supervisor.ps1"
$PowerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$TaskName = "AI-Reporter-$Port"
$DataDir = Join-Path $ProjectRoot "data"
$StopFile = Join-Path $DataDir "ai-reporter-$Port.stop"
$UserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

if (-not (Test-Path (Join-Path $ProjectRoot ".venv\Scripts\python.exe"))) {
    throw "Python environment not found. Create .venv and install project dependencies first."
}

$Arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $Supervisor + '" -Port ' + $Port
$Action = New-ScheduledTaskAction -Execute $PowerShell -Argument $Arguments -WorkingDirectory $ProjectRoot
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $UserId
$Principal = New-ScheduledTaskPrincipal -UserId $UserId -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "Starts and supervises the local AI-Reporter server for the signed-in user." -Force | Out-Null

$PidFile = Join-Path $ProjectRoot "data\ai-reporter-$Port.pid"
$ExistingPid = 0
if (Test-Path $PidFile) {
    [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ExistingPid)
}
$Existing = if ($ExistingPid -gt 0) {
    Get-CimInstance Win32_Process -Filter "ProcessId = $ExistingPid" -ErrorAction SilentlyContinue
} else { $null }

$ApiAlreadyRunning = $false
try {
    $Health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
    $ApiAlreadyRunning = $Health.PSObject.Properties.Name -contains "ollama"
} catch {}

if (-not ($Existing -and $Existing.CommandLine -match "run-server-supervisor\.ps1") -and -not $ApiAlreadyRunning) {
    Remove-Item $StopFile -Force -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName $TaskName
    Write-Output "Scheduled task $TaskName installed and started for $UserId."
} elseif ($ApiAlreadyRunning -and -not ($Existing -and $Existing.CommandLine -match "run-server-supervisor\.ps1")) {
    Write-Output "Scheduled task $TaskName installed. An existing AI-Reporter process is responding; the task will start the supervisor at the next logon."
} else {
    Write-Output "Scheduled task $TaskName installed. The existing supervisor is already running."
}
Write-Output "It starts at user logon and restarts the server process after unexpected exits."
Write-Output "Remove with: Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false"
