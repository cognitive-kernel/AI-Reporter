param([int]$Port = 8765)

$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$DataDir = Join-Path $ProjectRoot "data"
$LogDir = Join-Path $ProjectRoot "logs"
$PidFile = Join-Path $DataDir "ai-reporter-$Port.pid"
$StopFile = Join-Path $DataDir "ai-reporter-$Port.stop"
$LogFile = Join-Path $LogDir "server-$Port.log"

New-Item -ItemType Directory -Force -Path $DataDir, $LogDir | Out-Null
if (-not (Test-Path $Python)) {
    "[$(Get-Date -Format o)] Python environment not found: $Python" | Add-Content $LogFile
    exit 2
}

Set-Content -Path $PidFile -Value $PID -Encoding ascii
try {
    while (-not (Test-Path $StopFile)) {
        "[$(Get-Date -Format o)] Starting AI-Reporter on port $Port" | Add-Content $LogFile
        & $Python -m uvicorn app.main:app --host 127.0.0.1 --port $Port *>> $LogFile
        $ExitCode = $LASTEXITCODE
        "[$(Get-Date -Format o)] Uvicorn exited with code $ExitCode" | Add-Content $LogFile

        if (Test-Path $StopFile) { break }
        Start-Sleep -Seconds 5
    }
}
finally {
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Remove-Item $StopFile -Force -ErrorAction SilentlyContinue
    "[$(Get-Date -Format o)] AI-Reporter supervisor stopped" | Add-Content $LogFile
}
