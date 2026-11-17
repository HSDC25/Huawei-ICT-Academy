$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot

$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) {
    throw "uv is not installed. Install it first: https://docs.astral.sh/uv/getting-started/installation/"
}

# 项目使用 .uv-venv，不使用 .venv
$env:UV_PROJECT_ENVIRONMENT = (Join-Path $projectRoot ".uv-venv")
$python = Join-Path $projectRoot ".uv-venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Creating uv environment with Python 3.14.10 at .uv-venv..."
    uv venv --python 3.14.10 .uv-venv
}

$envFile = Join-Path $projectRoot ".env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $projectRoot ".env.example") $envFile
    Write-Host "Created .env from .env.example. Fill MAAS_API_KEY to enable real MaaS planning."
}

Write-Host "Syncing dependencies with uv..."
uv sync --all-groups

Write-Host "Python: $(& $python --version)"
Write-Host "YanLink demo: http://127.0.0.1:8000"
uv run python run.py