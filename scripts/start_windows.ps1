# Start AI-Reporter as persistent Windows Scheduled Tasks.
# Run from any PowerShell directory; tasks continue after this window is closed.
$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Installer = Join-Path $PSScriptRoot "install_windows_tasks.ps1"

if (-not (Test-Path (Join-Path $ProjectRoot "app\main.py"))) {
    throw "AI-Reporter project files were not found under: $ProjectRoot"
}
if (-not (Test-Path $Installer)) {
    throw "Windows task installer was not found: $Installer"
}

function Test-WorkerLockHeld {
    $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        return $false
    }

    $Probe = "from pathlib import Path; from app.config import get_settings; from app.jobs.worker_lock import WorkerLock; lock = WorkerLock(Path(get_settings().knowledge_db_path).with_suffix('.worker.lock')); acquired = lock.acquire(); print('free' if acquired else 'held'); lock.release() if acquired else None"
    Push-Location $ProjectRoot
    try {
        $Result = & $Python -c $Probe 2>$null
        return ($LASTEXITCODE -eq 0 -and "$Result".Trim() -eq "held")
    }
    finally {
        Pop-Location
    }
}

Push-Location $ProjectRoot
try {
    & $Installer
}
finally {
    Pop-Location
}

$HealthUrl = "http://127.0.0.1:8765/health/live"
$Deadline = (Get-Date).AddSeconds(45)
$Healthy = $false
while ((Get-Date) -lt $Deadline) {
    try {
        $Response = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 3
        if ($Response.StatusCode -eq 200) {
            $Healthy = $true
            break
        }
    }
    catch {
        Start-Sleep -Seconds 2
    }
}

if (-not $Healthy) {
    $ApiTask = Get-ScheduledTask -TaskName "AI-Reporter-API" -ErrorAction SilentlyContinue
    $ApiInfo = if ($ApiTask) { Get-ScheduledTaskInfo -TaskName "AI-Reporter-API" } else { $null }
    $LastResult = if ($ApiInfo) { $ApiInfo.LastTaskResult } else { "task-not-found" }
    throw "AI-Reporter API did not become healthy. Task last result: $LastResult. Check Task Scheduler history and data\logs\api.log."
}

$ApiState = (Get-ScheduledTask -TaskName "AI-Reporter-API").State
$WorkerState = (Get-ScheduledTask -TaskName "AI-Reporter-Scan-Worker").State
$WorkerLockHeld = if ($WorkerState -ne "Running") { Test-WorkerLockHeld } else { $false }
if ($ApiState -ne "Running" -or ($WorkerState -ne "Running" -and -not $WorkerLockHeld)) {
    throw "Scheduled task state is invalid. API=$ApiState; Worker=$WorkerState; WorkerLockHeld=$WorkerLockHeld. Check Task Scheduler history and data\logs\api.log."
}
if ($WorkerLockHeld) {
    Write-Host "An existing independent scan Worker already owns the worker lock; no duplicate Worker will be started."
}

Write-Host "AI-Reporter is running independently of this PowerShell window."
Write-Host "Web UI: $HealthUrl (open http://127.0.0.1:8765)"
Write-Host "Tasks: AI-Reporter-API and AI-Reporter-Scan-Worker"
Write-Host "This PowerShell window is only a monitor. Closing it does not stop API or scans."
Write-Host "Press Ctrl+C to close the monitor; scheduled tasks will continue."

while ($true) {
    Start-Sleep -Seconds 30
    foreach ($TaskName in @("AI-Reporter-API", "AI-Reporter-Scan-Worker")) {
        $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($Task -and $Task.State -ne "Running") {
            if ($TaskName -eq "AI-Reporter-Scan-Worker" -and (Test-WorkerLockHeld)) {
                Write-Host "[$(Get-Date -Format T)] An independent Worker owns the lock; no duplicate task restart is needed."
                continue
            }
            Write-Warning "$TaskName is $($Task.State); requesting Task Scheduler restart."
            Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        }
    }

    try {
        $Response = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 3
        if ($Response.StatusCode -eq 200) {
            Write-Host "[$(Get-Date -Format T)] API healthy; scan Worker is monitored independently."
        }
    }
    catch {
        Write-Warning "[$(Get-Date -Format T)] API health check failed. Task Scheduler restart policy remains active."
    }
}
