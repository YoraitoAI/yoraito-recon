<#
  Start yoraito-recon locally (Windows PowerShell).

    .\run-local.ps1               # create .venv if needed, install, start the web app, open the browser
    .\run-local.ps1 -Port 8000    # use another port
    .\run-local.ps1 -NoBrowser    # don't open a browser tab
    .\run-local.ps1 -UseHomeDb    # use ~/.yoraito-recon/data.duckdb (shared with the CLI) instead of ./.local-data

  Data is kept in .\.local-data\recon.duckdb by default (git-ignored). Delete that folder to start fresh,
  or use the "Reset all data" button in the UI.
#>
param(
  [int]$Port = 17843,
  [switch]$NoBrowser,
  [switch]$UseHomeDb
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path .venv\Scripts\python.exe)) {
  Write-Host 'Creating virtual environment (.venv)...'
  python -m venv .venv
}
$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'

# "Not installed yet" is an expected answer here, not an error: Windows PowerShell 5.1 would otherwise turn the
# import failure's stderr into a terminating error (we run with $ErrorActionPreference = 'Stop').
$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $py -c "import yoraito_recon, fastapi, duckdb, uvicorn, mcp" 2>$null | Out-Null
$importCode = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($importCode -ne 0) {
  Write-Host 'Installing yoraito-recon and its dependencies (first run only)...'
  & $py -m pip install --quiet -e ".[dev]"
  if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
}

# Optional .env (git-ignored) with settings such as the AI assistant's OPENROUTER_API_KEY. Only YORAITO_* and OPENROUTER_* names are read.
$envFile = Join-Path $PSScriptRoot '.env'
if (Test-Path $envFile) {
  foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*((?:YORAITO|OPENROUTER)_[A-Z0-9_]+)\s*=\s*(.*?)\s*$') {
      [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim('"').Trim("'"), 'Process')
    }
  }
}

if (-not $UseHomeDb) {
  New-Item -ItemType Directory -Force .local-data | Out-Null
  $env:YORAITO_DB_PATH = Join-Path $PSScriptRoot '.local-data\recon.duckdb'
}
$env:YORAITO_PORT = "$Port"
if ($NoBrowser) { $env:YORAITO_NO_BROWSER = '1' }

Write-Host "Starting on http://localhost:$Port  (Ctrl+C to stop)"
& $py -m yoraito_recon.web.app
