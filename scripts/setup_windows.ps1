# Setup local (Windows + SQLite, sem Docker)
# Contorna o bug do Python com caminhos acentuados (ex.: "Área de Trabalho")
# criando venv em caminho ASCII e junction em C:\dev\binance-trader.

$ErrorActionPreference = "Stop"

$ProjectReal = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Junction = "C:\dev\binance-trader"
$Venv = "C:\Users\$env:USERNAME\.venvs\binance-trader"

Write-Host "==> Projeto: $ProjectReal"
Write-Host "==> Junction: $Junction"
Write-Host "==> Venv: $Venv"

New-Item -ItemType Directory -Force -Path "C:\dev" | Out-Null
New-Item -ItemType Directory -Force -Path "C:\Users\$env:USERNAME\.venvs" | Out-Null

if (Test-Path $Junction) {
    cmd /c "rmdir `"$Junction`""
}
cmd /c "mklink /J `"$Junction`" `"$ProjectReal`""

if (-not (Test-Path "$Venv\Scripts\python.exe")) {
    python -m venv $Venv
}

$py = "$Venv\Scripts\python.exe"
& $py -m pip install -U pip
Set-Location $Junction
& $py -m pip install -e ".[dev]"

# hatch/pip pode gravar o caminho real com acento no .pth — forçamos ASCII
$pth = Get-ChildItem "$Venv\Lib\site-packages" -Filter "_editable_impl_*.pth" -ErrorAction SilentlyContinue
foreach ($f in $pth) {
    [System.IO.File]::WriteAllText($f.FullName, "$Junction`n", [System.Text.Encoding]::ASCII)
    Write-Host "==> Corrigido $($f.Name) -> $Junction"
}

if (-not (Test-Path "$Junction\.env")) {
    Copy-Item "$Junction\.env.example" "$Junction\.env"
    Write-Host "==> Criado .env a partir de .env.example"
}

& $py scripts\check_environment.py

Write-Host ""
Write-Host "Pronto (SQLite local, PaperBroker only)."
Write-Host "Ativar venv e rodar:"
Write-Host "  & '$py' -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000"
Write-Host "Dashboard: http://127.0.0.1:8000/"
