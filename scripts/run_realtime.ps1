# Run binance-trader continuously on this Windows machine (realtime agent).
# Usage (PowerShell):
#   cd C:\dev\binance-trader
#   .\scripts\run_realtime.ps1
#
# Optional env before start:
#   $env:BOT_AUTO_START="true"
#   $env:BOT_ENABLED="true"
#   $env:TRADING_ENABLED="true"
#   $env:BOT_INTERVAL="1m"
#   $env:BOT_POLL_SECONDS="5"

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (Test-Path "C:\dev\binance-trader") { $Root = "C:\dev\binance-trader" }

$py = Join-Path $env:USERPROFILE ".venvs\binance-trader\Scripts\python.exe"
if (-not (Test-Path $py)) {
  Write-Host "Python venv not found at $py" -ForegroundColor Red
  exit 1
}

Set-Location $Root

# Realtime defaults if not set
if (-not $env:BOT_POLL_SECONDS) { $env:BOT_POLL_SECONDS = "5" }
if (-not $env:BOT_REALTIME) { $env:BOT_REALTIME = "true" }
if (-not $env:BOT_AUTO_START) { $env:BOT_AUTO_START = "true" }
if (-not $env:BOT_ENABLED) { $env:BOT_ENABLED = "true" }

Write-Host "Starting realtime server at http://127.0.0.1:8000 ..." -ForegroundColor Cyan
Write-Host "Root: $Root" -ForegroundColor DarkGray
Write-Host "Mode comes from .env (testnet/paper/live). Live = REAL MONEY." -ForegroundColor Yellow

& $py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
