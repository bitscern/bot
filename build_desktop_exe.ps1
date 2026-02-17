param(
    [switch]$InstallDeps
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

if ($InstallDeps) {
    python -m pip install --upgrade pip
    python -m pip install pywebview pyinstaller
}

$iconPath = Join-Path $Root "app_icon.ico"
if (-not (Test-Path $iconPath)) {
    throw "Missing icon file: $iconPath"
}

python -m PyInstaller `
  --noconfirm `
  --clean `
  --specpath $Root `
  Web3AIAgentDesktop.spec

Write-Host "[DONE] EXE generated at: $Root\dist\Web3AIAgentDesktop.exe"
