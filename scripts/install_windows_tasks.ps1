# Run from the repository root in PowerShell as the Windows user who owns the SQL credentials.
# The API starts the detached scan worker automatically; only the API needs a Scheduled Task.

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

$Account = if ($env:USERDOMAIN) {
    "$env:USERDOMAIN\$env:USERNAME"
} else {
    $env:USERNAME
}

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $Account
$Principal = New-ScheduledTaskPrincipal -UserId $Account -LogonType Interactive -RunLevel Limited
$ApiAction = New-ScheduledTaskAction -Execute $Python -Argument "-m uvicorn app.main:app --host 127.0.0.1 --port 8765" -WorkingDirectory $ProjectRoot

foreach ($TaskName in @("AI-Reporter-Scan-Worker", "AI-Reporter-API")) {
    $Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($Existing) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
}

Register-ScheduledTask -TaskName "AI-Reporter-API" -Action $ApiAction -Trigger $Trigger -Principal $Principal -Settings $Settings -Description "AI-Reporter local API; launches its detached resumable SQL Server scan worker." -Force | Out-Null
Start-ScheduledTask -TaskName "AI-Reporter-API"

Write-Host "AI-Reporter API startup task was registered for $Account."
Write-Host "The detached scan worker starts automatically with the API."
Write-Host "API: http://127.0.0.1:8765"
Write-Host "Worker log: $ProjectRoot\data\scan-worker.log"
