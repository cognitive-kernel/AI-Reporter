# Run from the repository root in PowerShell as the Windows user who owns the SQL credentials.
# API and scan Worker are independent Scheduled Tasks; no PowerShell window is required.

$ErrorActionPreference = "Stop"
$ProjectRoot = (Get-Location).Path
if (-not (Test-Path (Join-Path $ProjectRoot "app\main.py"))) {
    throw "Run this script from the AI-Reporter repository root."
}

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $PythonCommand = Get-Command python.exe -ErrorAction Stop
    $Python = $PythonCommand.Source
}

$PowerShell = (Get-Command powershell.exe -ErrorAction Stop).Source
$ApiTaskScript = Join-Path $ProjectRoot "scripts\run_api_task.ps1"
if (-not (Test-Path $ApiTaskScript)) {
    throw "API task entrypoint was not found: $ApiTaskScript"
}

$Account = if ($env:USERDOMAIN) {
    "$env:USERDOMAIN\$env:USERNAME"
} else {
    $env:USERNAME
}

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $Account
$Principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType Interactive -RunLevel Limited

$WorkerAction = New-ScheduledTaskAction -Execute $Python -Argument "-m app.worker" -WorkingDirectory $ProjectRoot
$ApiArguments = '-NoProfile -ExecutionPolicy Bypass -File "' + $ApiTaskScript + '"'
$ApiAction = New-ScheduledTaskAction -Execute $PowerShell -Argument $ApiArguments -WorkingDirectory $ProjectRoot

foreach ($TaskName in @("AI-Reporter-Scan-Worker", "AI-Reporter-API")) {
    $Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($Existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
}

Register-ScheduledTask -TaskName "AI-Reporter-Scan-Worker" -Action $WorkerAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter independent resumable SQL Server scan worker." -Force | Out-Null
Register-ScheduledTask -TaskName "AI-Reporter-API" -Action $ApiAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter local API; scan worker runs in a separate task." -Force | Out-Null

Start-ScheduledTask -TaskName "AI-Reporter-Scan-Worker"
Start-ScheduledTask -TaskName "AI-Reporter-API"

Write-Host "AI-Reporter API and independent scan Worker tasks were registered for $Account."
Write-Host "API: http://127.0.0.1:8765"
Write-Host "Worker log: $ProjectRoot\data\logs\worker.log"
