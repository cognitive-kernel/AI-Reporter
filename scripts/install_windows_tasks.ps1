# Run from the repository root in an elevated Windows PowerShell 5.1 session.
# Creates independent startup tasks for the API and the durable scan worker.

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

$Account = "$env:USERDOMAIN\$env:USERNAME"
$Credential = Get-Credential -UserName $Account -Message "Windows account used to run AI-Reporter at startup"
$Password = $Credential.GetNetworkCredential().Password

$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$Principal = New-ScheduledTaskPrincipal -UserId $Credential.UserName -LogonType Password -RunLevel Highest
$Trigger = New-ScheduledTaskTrigger -AtStartup

$ApiAction = New-ScheduledTaskAction -Execute $Python -Argument "-m uvicorn app.main:app --host 127.0.0.1 --port 8765" -WorkingDirectory $ProjectRoot
$WorkerAction = New-ScheduledTaskAction -Execute $Python -Argument "-m app.worker" -WorkingDirectory $ProjectRoot

Register-ScheduledTask -TaskName "AI-Reporter-API" -Action $ApiAction -Trigger $Trigger -Principal $Principal -Settings $Settings -User $Credential.UserName -Password $Password -Force | Out-Null
Register-ScheduledTask -TaskName "AI-Reporter-Scan-Worker" -Action $WorkerAction -Trigger $Trigger -Principal $Principal -Settings $Settings -User $Credential.UserName -Password $Password -Force | Out-Null

Start-ScheduledTask -TaskName "AI-Reporter-API"
Start-ScheduledTask -TaskName "AI-Reporter-Scan-Worker"

Write-Host "AI-Reporter API and scan worker tasks were registered and started."
Write-Host "API: http://127.0.0.1:8765"
Write-Host "Worker log: $ProjectRoot\data\logs\worker.log"
