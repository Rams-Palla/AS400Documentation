param(
    [int]$Port = 8000,
    [string]$Python = ".venv\Scripts\python.exe",
    [string]$Project,
    [string]$Data = '.runtime/headless'
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path $Python)) { throw 'Install Python dependencies into the virtual environment first.' }
if (-not $Project) {
    $Project = (Get-Content -LiteralPath 'samples/execution-results.json' -Raw | ConvertFrom-Json).project_id
}
$env:APP_MODE = 'local'
$env:APP_DATA = $Data
& $Python -m app.cli serve $Project --port $Port
exit $LASTEXITCODE
