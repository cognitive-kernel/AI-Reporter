# Register API and scan Worker as independent, restartable Windows tasks.
# Run from the repository root as the Windows user that owns the SQL credentials.
$ErrorActionPreference = "Stop"
$ProjectRoot = (Get-Location).Path
if (-not (Test-Path (Join-Path $ProjectRoot "app\main.py"))) {
    throw "Run this script from the AI-Reporter repository root."
}

$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "The project virtual environment is missing. Create .venv and install project dependencies before registering tasks."
}
& $Python -c "import uvicorn, app.main, scripts.run_api_task, scripts.run_worker_task"
if ($LASTEXITCODE -ne 0) {
    throw "The project virtual environment cannot import AI-Reporter dependencies. Repair .venv before registering tasks."
}

$Account = if ($env:USERDOMAIN) {
    "$env:USERDOMAIN\$env:USERNAME"
} else {
    $env:USERNAME
}

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $Account
$Principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType Interactive -RunLevel Limited

$WorkerAction = New-ScheduledTaskAction -Execute $Python -Argument "-m scripts.run_worker_task" -WorkingDirectory $ProjectRoot
$ApiAction = New-ScheduledTaskAction -Execute $Python -Argument "-m scripts.run_api_task" -WorkingDirectory $ProjectRoot

# Never stop or unregister an existing task during an install/update.
# In particular, replacing the Worker task can interrupt an active scan.
$WorkerTask = Get-ScheduledTask -TaskName "AI-Reporter-Scan-Worker" -ErrorAction SilentlyContinue
$ApiTask = Get-ScheduledTask -TaskName "AI-Reporter-API" -ErrorAction SilentlyContinue

if (-not $WorkerTask) {
    Register-ScheduledTask -TaskName "AI-Reporter-Scan-Worker" -Action $WorkerAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter independent resumable SQL Server scan worker." | Out-Null
}
if (-not $ApiTask) {
    Register-ScheduledTask -TaskName "AI-Reporter-API" -Action $ApiAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter local API; scan worker runs in a separate task." | Out-Null
}

# Existing registrations may contain obsolete executable paths or entrypoints.
# Update their definitions in place; do not stop, unregister, or replace a running
# task, so an active scan keeps its current process and checkpoint state.
Set-ScheduledTask -TaskName "AI-Reporter-Scan-Worker" -Action $WorkerAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter independent resumable SQL Server scan worker." -Force | Out-Null
Set-ScheduledTask -TaskName "AI-Reporter-API" -Action $ApiAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter local API; scan worker runs in a separate task." -Force | Out-Null

$WorkerTask = Get-ScheduledTask -TaskName "AI-Reporter-Scan-Worker"
$ApiTask = Get-ScheduledTask -TaskName "AI-Reporter-API"
if ($WorkerTask.State -ne "Running") {
    Start-ScheduledTask -TaskName "AI-Reporter-Scan-Worker"
}
if ($ApiTask.State -ne "Running") {
    Start-ScheduledTask -TaskName "AI-Reporter-API"
}

Write-Host "AI-Reporter API and independent scan Worker tasks were registered for $Account."
Write-Host "API: http://127.0.0.1:8765"
Write-Host "API log: $ProjectRoot\data\logs\api.log"
Write-Host "Worker log: $ProjectRoot\data\logs\worker.log"
