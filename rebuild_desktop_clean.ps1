# 完全清理并重新打包桌面 exe（修复 app_frontend.py _MEI 错误）
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

Write-Host "Removing old build artifacts..."
Remove-Item -Recurse -Force build -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force dist -ErrorAction SilentlyContinue

Write-Host "Rebuilding..."
& "$Root\build_desktop_exe.ps1"

Write-Host ""
Write-Host "Use the new exe: $Root\dist\Web3AIAgentDesktop.exe"
