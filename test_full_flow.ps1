param(
    [int]$ProbeSeconds = 60,
    [int]$ProbeIntervalSeconds = 3,
    [switch]$KeepRunning
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

function Write-Step {
    param([string]$Message)
    Write-Host ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message)
}

function Invoke-LocalHttpProbe {
    param(
        [string]$Uri,
        [int]$TimeoutSec = 5
    )
    try {
        $resp = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec $TimeoutSec
        if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
            return $true
        }
        return $false
    } catch {
        return $false
    }
}

function Test-PidFileAlive {
    param([string]$Name)
    $pidFile = Join-Path $Root ".run\$Name.pid"
    if (-not (Test-Path $pidFile)) {
        return $false
    }

    $raw = (Get-Content -Path $pidFile -Raw).Trim()
    $procPid = 0
    [void][int]::TryParse($raw, [ref]$procPid)
    if ($procPid -le 0) {
        return $false
    }

    return [bool](Get-Process -Id $procPid -ErrorAction SilentlyContinue)
}

function Show-LogTail {
    param(
        [string]$Path,
        [int]$Lines = 40
    )
    if (Test-Path $Path) {
        Write-Host "----- $Path (tail $Lines) -----"
        Get-Content -Path $Path -Tail $Lines
    } else {
        Write-Host "----- $Path not found -----"
    }
}

$startScript = Join-Path $Root "start_all.ps1"
$stopScript = Join-Path $Root "stop_all.ps1"

if (-not (Test-Path $startScript)) { throw "start_all.ps1 not found." }
if (-not (Test-Path $stopScript)) { throw "stop_all.ps1 not found." }
if ($ProbeSeconds -lt 5) { throw "ProbeSeconds must be >= 5." }
if ($ProbeIntervalSeconds -lt 1) { throw "ProbeIntervalSeconds must be >= 1." }

$probeRounds = [Math]::Ceiling($ProbeSeconds / $ProbeIntervalSeconds)
$endpoint = "http://127.0.0.1:8501"

Write-Step "Stopping existing services..."
& $stopScript

Write-Step "Starting services..."
& $startScript
if (-not $?) {
    Write-Step "Start script reported failure."
    Show-LogTail -Path (Join-Path $Root "streamlit.err.log")
    Show-LogTail -Path (Join-Path $Root "worker.err.log")
    Show-LogTail -Path (Join-Path $Root "dingtalk_listener.err.log")
    exit 1
}

$okCount = 0
for ($i = 1; $i -le $probeRounds; $i++) {
    $ok = Invoke-LocalHttpProbe -Uri $endpoint -TimeoutSec 5
    if ($ok) {
        $okCount++
        Write-Step "Probe $i/$probeRounds OK: $endpoint"
    } else {
        Write-Step "Probe $i/$probeRounds FAIL: $endpoint"
    }
    Start-Sleep -Seconds $ProbeIntervalSeconds
}

$streamlitPidAlive = Test-PidFileAlive -Name "streamlit"
$workerPidAlive = Test-PidFileAlive -Name "worker"
$dingtalkPidAlive = Test-PidFileAlive -Name "dingtalk_listener"

$failures = @()
if ($okCount -eq 0) {
    $failures += "Streamlit endpoint probe never succeeded."
}
if (-not $streamlitPidAlive) {
    $failures += "streamlit PID file points to a non-running process."
}
if (-not $workerPidAlive) {
    $failures += "worker PID file points to a non-running process."
}
if (-not $dingtalkPidAlive) {
    $failures += "dingtalk_listener PID file points to a non-running process."
}

if ($failures.Count -gt 0) {
    Write-Step "FULL FLOW TEST FAILED:"
    foreach ($f in $failures) {
        Write-Host "  - $f"
    }
    Show-LogTail -Path (Join-Path $Root "streamlit.out.log")
    Show-LogTail -Path (Join-Path $Root "streamlit.err.log")
    Show-LogTail -Path (Join-Path $Root "worker.out.log")
    Show-LogTail -Path (Join-Path $Root "worker.err.log")
    Show-LogTail -Path (Join-Path $Root "dingtalk_listener.out.log")
    Show-LogTail -Path (Join-Path $Root "dingtalk_listener.err.log")

    if (-not $KeepRunning) {
        Write-Step "Cleaning up services..."
        & $stopScript
    }
    exit 1
}

Write-Step "FULL FLOW TEST PASSED. Probe success count: $okCount/$probeRounds"
if (-not $KeepRunning) {
    Write-Step "Cleaning up services..."
    & $stopScript
}
