$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$RunDir = Join-Path $Root ".run"
if (-not (Test-Path $RunDir)) {
    New-Item -ItemType Directory -Path $RunDir | Out-Null
}

$HeartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
$StreamlitPidFile = Join-Path $RunDir "streamlit.pid"
$WorkerPidFile = Join-Path $RunDir "worker.pid"
$ListenerPidFile = Join-Path $RunDir "dingtalk_listener.pid"
$WatchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"

function Test-Alive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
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
    } catch {}
    return 0
}

$streamlitPid = Get-ListeningPidByPort -Port 8501
if (Test-Alive -ProcessId $streamlitPid) {
    Set-Content -Path $StreamlitPidFile -Value $streamlitPid -Encoding ascii
    Write-Host "[REPAIR] streamlit.pid => $streamlitPid"
} else {
    Write-Host "[REPAIR] streamlit not detected on port 8501"
}

if (Test-Path $HeartbeatFile) {
    try {
        $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
        $workerPid = 0
        [void][int]::TryParse([string]$hb.pid, [ref]$workerPid)
        if (Test-Alive -ProcessId $workerPid) {
            Set-Content -Path $WorkerPidFile -Value $workerPid -Encoding ascii
            Write-Host "[REPAIR] worker.pid => $workerPid"
        } else {
            Write-Host "[REPAIR] worker heartbeat pid not alive: $workerPid"
        }
    } catch {
        Write-Host "[REPAIR] worker heartbeat parse failed: $($_.Exception.Message)"
    }
}

if (Test-Path $WatchdogPidFile) {
    $raw = (Get-Content -Path $WatchdogPidFile -Raw).Trim()
    $watchdogPid = 0
    [void][int]::TryParse($raw, [ref]$watchdogPid)
    if (Test-Alive -ProcessId $watchdogPid) {
        Set-Content -Path $ListenerPidFile -Value $watchdogPid -Encoding ascii
        Write-Host "[REPAIR] dingtalk_listener.pid => $watchdogPid"
    } else {
        Write-Host "[REPAIR] dingtalk watchdog pid not alive: $watchdogPid"
    }
}

Write-Host "[DONE] runtime pid repair finished."
