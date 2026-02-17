$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$taskName = "Web3AIAgent_DingTalkListener"
$runner = Join-Path $Root "run_dingtalk_listener.ps1"
if (-not (Test-Path $runner)) {
    throw "Missing runner script: $runner"
}

# Stop old watchdog if exists.
$watchdogPidFile = Join-Path $Root ".run\\dingtalk_watchdog.pid"
if (Test-Path $watchdogPidFile) {
    $raw = (Get-Content -Path $watchdogPidFile -Raw).Trim()
    $oldPid = 0
    [void][int]::TryParse($raw, [ref]$oldPid)
    if ($oldPid -gt 0) {
        Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -Path $watchdogPidFile -Force -ErrorAction SilentlyContinue
}

$escapedRunner = $runner.Replace('"', '""')
$tr = "powershell -NoProfile -ExecutionPolicy Bypass -File `"$escapedRunner`""

schtasks /Create /TN $taskName /SC ONLOGON /TR $tr /F | Out-Host
schtasks /Run /TN $taskName | Out-Host

Start-Sleep -Seconds 4

$q = schtasks /Query /TN $taskName /FO LIST /V
$q | Out-Host

Write-Host "[DONE] Task installed and started: $taskName"
