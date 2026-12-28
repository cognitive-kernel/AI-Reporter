param([int]$Port = 8765)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$DataDir = Join-Path $ProjectRoot "data"
$LogDir = Join-Path $ProjectRoot "logs"
$PidFile = Join-Path $DataDir "ai-reporter-$Port.pid"
if (-not (Test-Path $Python)) { throw "Python environment not found: $Python" }
New-Item -ItemType Directory -Force -Path $DataDir, $LogDir | Out-Null
if (Test-Path $PidFile) {
    $ExistingPid = 0
    [void][int]::TryParse((Get-Content $PidFile -Raw).Trim(), [ref]$ExistingPid)
    if ($ExistingPid -gt 0 -and (Get-Process -Id $ExistingPid -ErrorAction SilentlyContinue)) {
        Write-Output "AI-Reporter is already running. PID=$ExistingPid Port=$Port"
        exit 0
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}
$Stdout = Join-Path $LogDir "server-$Port.out.log"
$Stderr = Join-Path $LogDir "server-$Port.err.log"
$Arguments = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port")
$Process = Start-Process -FilePath $Python -ArgumentList $Arguments -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
Set-Content -Path $PidFile -Value $Process.Id -Encoding ascii
Start-Sleep -Seconds 2
if (-not (Get-Process -Id $Process.Id -ErrorAction SilentlyContinue)) {
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    throw "AI-Reporter exited during startup. Check $Stderr"
}
Write-Output "AI-Reporter started independently of this PowerShell window. PID=$($Process.Id) URL=http://127.0.0.1:$Port"
Write-Output "Logs: $LogDir"
