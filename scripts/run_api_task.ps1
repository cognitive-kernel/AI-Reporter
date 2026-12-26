# Compatibility entrypoint. The API is hosted by Python, not by this PowerShell process.
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "The project virtual environment is missing: $Python"
}
Set-Location $ProjectRoot
& $Python -m scripts.run_api_task
exit $LASTEXITCODE
