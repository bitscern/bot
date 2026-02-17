$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$RunDir = Join-Path $Root ".run"
if (-not (Test-Path $RunDir)) {
    New-Item -ItemType Directory -Path $RunDir | Out-Null
}

$pidFile = Join-Path $RunDir "worker_monitor.pid"
if (Test-Path $pidFile) {
    $raw = (Get-Content -Path $pidFile -Raw).Trim()
    $procPid = 0
    [void][int]::TryParse($raw, [ref]$procPid)
    if ($procPid -gt 0 -and (Get-Process -Id $procPid -ErrorAction SilentlyContinue)) {
        Write-Host "[SKIP] worker_monitor already running. PID=$procPid"
        exit 0
    }
    Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
}

$script = Join-Path $Root "monitor_worker.ps1"
$args = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $script)
$proc = Start-Process -FilePath "powershell" -ArgumentList $args -WorkingDirectory $Root -WindowStyle Minimized -PassThru
Set-Content -Path $pidFile -Value $proc.Id -Encoding ascii
Write-Host "[OK] worker_monitor started. PID=$($proc.Id)"
