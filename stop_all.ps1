$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root
$notifyScript = Join-Path $Root "send_dingtalk_notify.ps1"

$RunDir = Join-Path $Root ".run"
$HeartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
$DingTalkChildPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"

function Stop-ManagedProcess {
    param([string]$Name)

    $pidFile = Join-Path $RunDir "${Name}.pid"
    if (-not (Test-Path $pidFile)) {
        Write-Host "[SKIP] $Name has no PID file."
        return
    }

    $pidRaw = (Get-Content -Path $pidFile -Raw).Trim()
    $procId = 0
    [void][int]::TryParse($pidRaw, [ref]$procId)

    if ($procId -gt 0) {
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($proc) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
            Write-Host "[OK] $Name stopped. PID=$procId"
        } else {
            Write-Host "[SKIP] $Name PID=$procId is not running."
        }
    } else {
        Write-Host "[WARN] $Name PID file is invalid: $pidRaw"
    }

    Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
}

function Stop-ProcessIfAlive {
    param([int]$ProcessId, [string]$Label)
    if ($ProcessId -le 0) { return }
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "[OK] $Label stopped. PID=$ProcessId"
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

Stop-ManagedProcess -Name "streamlit"
Stop-ManagedProcess -Name "worker"
Stop-ManagedProcess -Name "dingtalk_listener"
Stop-ManagedProcess -Name "dingtalk_watchdog"
Stop-ManagedProcess -Name "worker_monitor"

# Fallback cleanup for stale pid files.
$streamlitPid = Get-ListeningPidByPort -Port 8501
if ($streamlitPid -gt 0) {
    Stop-ProcessIfAlive -ProcessId $streamlitPid -Label "streamlit(fallback)"
}

if (Test-Path $HeartbeatFile) {
    try {
        $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
        $workerPid = 0
        [void][int]::TryParse([string]$hb.pid, [ref]$workerPid)
        Stop-ProcessIfAlive -ProcessId $workerPid -Label "worker(fallback)"
    } catch {}
}

if (Test-Path $DingTalkChildPidFile) {
    $raw = (Get-Content -Path $DingTalkChildPidFile -Raw).Trim()
    $childPid = 0
    [void][int]::TryParse($raw, [ref]$childPid)
    Stop-ProcessIfAlive -ProcessId $childPid -Label "dingtalk_listener_child(fallback)"
    Remove-Item -Path $DingTalkChildPidFile -Force -ErrorAction SilentlyContinue
}

Write-Host "[DONE] One-click stop finished."
if (Test-Path $notifyScript) {
    $hostName = [System.Net.Dns]::GetHostName()
    $msg = "【系统通知】$hostName 已停止运行。"
    powershell -NoProfile -ExecutionPolicy Bypass -File $notifyScript -Message $msg -Silent | Out-Null
}
