param([int]$Port = 8765)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$PowerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$DataDir = Join-Path $ProjectRoot "data"
$LogDir = Join-Path $ProjectRoot "logs"
$PidFile = Join-Path $DataDir "ai-reporter-$Port.pid"
$StopFile = Join-Path $DataDir "ai-reporter-$Port.stop"
$Supervisor = Join-Path $PSScriptRoot "run-server-supervisor.ps1"

if (-not (Test-Path $Python)) { throw "Python environment not found: $Python" }
New-Item -ItemType Directory -Force -Path $DataDir, $LogDir | Out-Null

try {
    $ExistingHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
    if ($ExistingHealth.PSObject.Properties.Name -contains "ollama") {
        Write-Output "AI-Reporter is already responding on port $Port. Stop the existing manually-started process before enabling supervision."
        exit 0
    }
} catch {}

if (Test-Path $PidFile) {
    $ExistingPid = 0
    [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ExistingPid)
    $Existing = if ($ExistingPid -gt 0) {
        Get-CimInstance Win32_Process -Filter "ProcessId = $ExistingPid" -ErrorAction SilentlyContinue
    } else { $null }
    if ($Existing -and $Existing.CommandLine -match "run-server-supervisor\.ps1") {
        Write-Output "AI-Reporter supervisor is already running. PID=$ExistingPid Port=$Port"
        exit 0
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

Remove-Item $StopFile -Force -ErrorAction SilentlyContinue
$BootstrapOut = Join-Path $LogDir "supervisor-$Port.out.log"
$BootstrapErr = Join-Path $LogDir "supervisor-$Port.err.log"
$Arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$Supervisor`"", "-Port", "$Port")
$Process = Start-Process -FilePath $PowerShell -ArgumentList $Arguments -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $BootstrapOut -RedirectStandardError $BootstrapErr
Start-Sleep -Seconds 2
if (-not (Get-Process -Id $Process.Id -ErrorAction SilentlyContinue)) {
    throw "AI-Reporter supervisor exited during startup. Check $BootstrapErr"
}
$Healthy = $false
for ($Attempt = 0; $Attempt -lt 15; $Attempt++) {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
        $Healthy = $true
        break
    } catch {
        Start-Sleep -Seconds 1
    }
}
if (-not $Healthy) {
    Write-Warning "Supervisor is running, but the API did not become healthy within 15 seconds. Check $LogDir\server-$Port.log"
    exit 2
}
Write-Output "AI-Reporter started independently of this PowerShell window. Supervisor PID=$($Process.Id) URL=http://127.0.0.1:$Port"
Write-Output "The supervisor restarts Uvicorn after an unexpected exit. Logs: $LogDir"
