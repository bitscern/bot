param(
    [int]$HeartbeatStaleSeconds = 180
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$RunDir = Join-Path $Root ".run"
$HeartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
$StreamlitPidFile = Join-Path $RunDir "streamlit.pid"
$WorkerPidFile = Join-Path $RunDir "worker.pid"
$DingTalkPidFile = Join-Path $RunDir "dingtalk_listener.pid"
$DingTalkWatchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
$DingTalkChildPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"
$WorkerMonitorPidFile = Join-Path $RunDir "worker_monitor.pid"

function Test-Alive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Get-PidFromFile {
    param([string]$Name)
    $pidFile = Join-Path $RunDir "$Name.pid"
    if (-not (Test-Path $pidFile)) {
        return $null
    }
    $raw = (Get-Content -Path $pidFile -Raw).Trim()
    $procPid = 0
    [void][int]::TryParse($raw, [ref]$procPid)
    if ($procPid -le 0) {
        return $null
    }
    return $procPid
}

function Show-ServiceStatus {
    param([string]$Name)
    $procPid = Get-PidFromFile -Name $Name
    if ($null -eq $procPid) {
        Write-Host "[FAIL] $Name pid file missing or invalid."
        return
    }
    if (Test-Alive -ProcessId $procPid) {
        Write-Host "[OK]   $Name running, pid=$procPid"
    } else {
        Write-Host "[FAIL] $Name not running, pid file=$procPid"
    }
}

function Get-ListeningPidByPort {
    param([int]$Port)
    try {
        $lines = netstat -ano -p TCP | Select-String -Pattern "LISTENING"
        foreach ($line in $lines) {
            $text = ($line.ToString() -replace "\s+", " ").Trim()
            if ($text -match ":(\d+)\s+.+\s+LISTENING\s+(\d+)$") {
                $foundPort = [int]$Matches[1]
                $foundPid = [int]$Matches[2]
                if ($foundPort -eq $Port -and $foundPid -gt 0) {
                    return $foundPid
                }
            }
        }
    } catch {
        return 0
    }
    return 0
}

function Sync-PidFiles {
    if (Test-Path $HeartbeatFile) {
        try {
            $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
            $hbPid = 0
            [void][int]::TryParse([string]$hb.pid, [ref]$hbPid)
            if (Test-Alive -ProcessId $hbPid) {
                Set-Content -Path $WorkerPidFile -Value $hbPid -Encoding ascii
            }
        } catch {}
    }

    $streamlitPid = Get-ListeningPidByPort -Port 8501
    if (Test-Alive -ProcessId $streamlitPid) {
        Set-Content -Path $StreamlitPidFile -Value $streamlitPid -Encoding ascii
    }

    if (Test-Path $DingTalkWatchdogPidFile) {
        $raw = (Get-Content -Path $DingTalkWatchdogPidFile -Raw).Trim()
        $watchdogPid = 0
        [void][int]::TryParse($raw, [ref]$watchdogPid)
        if (Test-Alive -ProcessId $watchdogPid) {
            Set-Content -Path $DingTalkPidFile -Value $watchdogPid -Encoding ascii
        }
    }
}

Sync-PidFiles

Write-Host "== Service Status =="
$streamlitPid = Get-ListeningPidByPort -Port 8501
if (Test-Alive -ProcessId $streamlitPid) {
    Set-Content -Path $StreamlitPidFile -Value $streamlitPid -Encoding ascii
    Write-Host "[OK]   streamlit running (port 8501), pid=$streamlitPid"
} else {
    Write-Host "[FAIL] streamlit not listening on 8501."
}

$workerAlive = $false
$workerPidFromHb = 0
if (Test-Path $HeartbeatFile) {
    try {
        $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
        [void][int]::TryParse([string]$hb.pid, [ref]$workerPidFromHb)
        $workerAlive = Test-Alive -ProcessId $workerPidFromHb
        if ($workerAlive) {
            Set-Content -Path $WorkerPidFile -Value $workerPidFromHb -Encoding ascii
        }
    } catch {}
}
if ($workerAlive) {
    Write-Host "[OK]   worker running (heartbeat), pid=$workerPidFromHb"
} else {
    Write-Host "[FAIL] worker not running by heartbeat pid."
}

Show-ServiceStatus -Name "dingtalk_listener"
Show-ServiceStatus -Name "dingtalk_watchdog"
Show-ServiceStatus -Name "worker_monitor"
if (-not (Test-Path $DingTalkChildPidFile)) {
    Write-Host "[FAIL] dingtalk_listener child pid file missing."
} else {
    $raw = (Get-Content -Path $DingTalkChildPidFile -Raw).Trim()
    $childPid = 0
    [void][int]::TryParse($raw, [ref]$childPid)
    if (Test-Alive -ProcessId $childPid) {
        Write-Host "[OK]   dingtalk_listener child running, pid=$childPid"
    } else {
        Write-Host "[FAIL] dingtalk_listener child not running, pid file=$childPid"
    }
}

Write-Host ""
Write-Host "== Worker Heartbeat =="
if (-not (Test-Path $HeartbeatFile)) {
    Write-Host "[FAIL] heartbeat file missing: $HeartbeatFile"
    exit 1
}

try {
    $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
    $hbTime = [DateTimeOffset]::Parse($hb.updated_at).UtcDateTime
    $now = (Get-Date).ToUniversalTime()
    $age = [Math]::Round(($now - $hbTime).TotalSeconds, 1)
    $state = [string]$hb.state
    $cycle = [string]$hb.cycle
    $isRunning = [string]$hb.is_running
    $pidInHb = [string]$hb.pid

    Write-Host "updated_at(UTC): $($hb.updated_at)"
    Write-Host "age_seconds: $age"
    Write-Host "state: $state"
    Write-Host "cycle: $cycle"
    Write-Host "is_running: $isRunning"
    Write-Host "pid: $pidInHb"

    $hbPidInt = 0
    [void][int]::TryParse([string]$hb.pid, [ref]$hbPidInt)
    if ($age -le $HeartbeatStaleSeconds -and (Test-Alive -ProcessId $hbPidInt)) {
        Write-Host "[OK]   worker heartbeat is fresh."
    } else {
        Write-Host "[FAIL] worker heartbeat stale or pid not alive (> $HeartbeatStaleSeconds s)."
        exit 1
    }
} catch {
    Write-Host "[FAIL] heartbeat parse failed: $($_.Exception.Message)"
    exit 1
}
