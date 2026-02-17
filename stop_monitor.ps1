$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$pidFile = Join-Path $Root ".run\worker_monitor.pid"
if (-not (Test-Path $pidFile)) {
    Write-Host "[SKIP] worker_monitor pid file not found."
    exit 0
}

$raw = (Get-Content -Path $pidFile -Raw).Trim()
$procPid = 0
[void][int]::TryParse($raw, [ref]$procPid)
if ($procPid -gt 0) {
    $proc = Get-Process -Id $procPid -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $procPid -Force -ErrorAction SilentlyContinue
        Write-Host "[OK] worker_monitor stopped. PID=$procPid"
    } else {
        Write-Host "[SKIP] worker_monitor PID=$procPid not running."
    }
}
Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
