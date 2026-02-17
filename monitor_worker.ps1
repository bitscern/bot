param(
    [int]$CheckIntervalSeconds = 15,
    [int]$HeartbeatStaleSeconds = 180,
    [int]$AlertCooldownSeconds = 300,
    [string]$DingTalkWebhook = "",
    [switch]$DisableDingTalk,
    [switch]$Once
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$RunDir = Join-Path $Root ".run"
$HeartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
$WorkerPidFile = Join-Path $RunDir "worker.pid"
$StreamlitPidFile = Join-Path $RunDir "streamlit.pid"
$DingTalkPidFile = Join-Path $RunDir "dingtalk_listener.pid"
$DingTalkChildPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"
$MonitorLog = Join-Path $Root "monitor_worker.log"

function Write-MonitorLog {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Host $line
    Add-Content -Path $MonitorLog -Value $line -Encoding UTF8
}

function Read-EnvVarFromDotEnv {
    param([string]$Key)
    $envPath = Join-Path $Root ".env"
    if (-not (Test-Path $envPath)) { return "" }
    $lines = Get-Content -Path $envPath
    foreach ($line in $lines) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        if ($trimmed.StartsWith("export ")) {
            $trimmed = $trimmed.Substring(7).Trim()
        }
        if ($trimmed -notmatch "=") { continue }
        $parts = $trimmed.Split("=", 2)
        $k = $parts[0].Trim()
        $v = $parts[1].Trim()
        if ($k -eq $Key) {
            if ($v.Length -ge 2 -and (($v.StartsWith("'") -and $v.EndsWith("'")) -or ($v.StartsWith('"') -and $v.EndsWith('"')))) {
                $v = $v.Substring(1, $v.Length - 2)
            }
            return $v
        }
    }
    return ""
}

function Test-Alive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Get-PidAliveFromFile {
    param([string]$PidFile)
    $result = [ordered]@{
        HasPidFile = $false
        Pid = 0
        Alive = $false
    }
    if (-not (Test-Path $PidFile)) {
        return [PSCustomObject]$result
    }
    $result.HasPidFile = $true
    $raw = (Get-Content -Path $PidFile -Raw).Trim()
    $procPid = 0
    [void][int]::TryParse($raw, [ref]$procPid)
    $result.Pid = $procPid
    $result.Alive = (Test-Alive -ProcessId $procPid)
    return [PSCustomObject]$result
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

function Get-SystemHealth {
    $result = [ordered]@{
        IsHealthy = $false
        StreamlitPid = 0
        StreamlitAlive = $false
        WorkerPid = 0
        WorkerPidAlive = $false
        DingTalkPid = 0
        DingTalkAlive = $false
        HeartbeatExists = $false
        HeartbeatAgeSeconds = -1
        HeartbeatState = ""
        Reason = ""
    }

    $streamlitPid = Get-ListeningPidByPort -Port 8501
    $streamlitStatus = [PSCustomObject]@{
        HasPidFile = $true
        Pid = $streamlitPid
        Alive = (Test-Alive -ProcessId $streamlitPid)
    }
    if ($streamlitStatus.Alive) {
        Set-Content -Path $StreamlitPidFile -Value $streamlitPid -Encoding ascii
    }

    $workerStatus = Get-PidAliveFromFile -PidFile $WorkerPidFile
    $dingtalkStatus = Get-PidAliveFromFile -PidFile $DingTalkPidFile
    $dingtalkChildStatus = Get-PidAliveFromFile -PidFile $DingTalkChildPidFile

    $result.StreamlitPid = $streamlitStatus.Pid
    $result.StreamlitAlive = $streamlitStatus.Alive
    $result.WorkerPid = $workerStatus.Pid
    $result.WorkerPidAlive = $workerStatus.Alive
    $result.DingTalkPid = $dingtalkStatus.Pid
    $result.DingTalkAlive = $dingtalkStatus.Alive

    if (-not $workerStatus.HasPidFile) {
        $result.Reason = "worker.pid missing"
        return [PSCustomObject]$result
    }
    if (-not $dingtalkStatus.HasPidFile) {
        $result.Reason = "dingtalk_listener.pid missing"
        return [PSCustomObject]$result
    }

    if (-not (Test-Path $HeartbeatFile)) {
        $result.Reason = "worker heartbeat missing"
        return [PSCustomObject]$result
    }

    $result.HeartbeatExists = $true
    try {
        $hb = Get-Content -Path $HeartbeatFile -Raw | ConvertFrom-Json
        $hbTime = [DateTimeOffset]::Parse($hb.updated_at).UtcDateTime
        $now = (Get-Date).ToUniversalTime()
        $age = [Math]::Round(($now - $hbTime).TotalSeconds, 1)
        $result.HeartbeatAgeSeconds = $age
        $result.HeartbeatState = [string]$hb.state
    } catch {
        $result.Reason = "heartbeat parse failed"
        return [PSCustomObject]$result
    }

    if (-not $result.StreamlitAlive) {
        $result.Reason = "streamlit not listening on 8501"
        return [PSCustomObject]$result
    }
    if (-not $result.WorkerPidAlive) {
        $result.Reason = "worker process not alive (pid=$($result.WorkerPid))"
        return [PSCustomObject]$result
    }
    if (-not $result.DingTalkAlive) {
        $result.Reason = "dingtalk_listener process not alive (pid=$($result.DingTalkPid))"
        return [PSCustomObject]$result
    }
    if (-not $dingtalkChildStatus.Alive) {
        $result.Reason = "dingtalk_listener child not alive"
        return [PSCustomObject]$result
    }
    if ($result.HeartbeatAgeSeconds -gt $HeartbeatStaleSeconds) {
        $result.Reason = "heartbeat stale ($($result.HeartbeatAgeSeconds)s > ${HeartbeatStaleSeconds}s)"
        return [PSCustomObject]$result
    }

    $result.IsHealthy = $true
    $result.Reason = "healthy"
    return [PSCustomObject]$result
}

function Send-DingTalkText {
    param(
        [string]$Webhook,
        [string]$Text
    )
    if (-not $Webhook) { return $false }
    $notifyScript = Join-Path $Root "send_dingtalk_notify.ps1"
    if (-not (Test-Path $notifyScript)) { return $false }
    & powershell -NoProfile -ExecutionPolicy Bypass -File $notifyScript -Webhook $Webhook -Message $Text -Silent | Out-Null
    return ($LASTEXITCODE -eq 0)
}

if (-not $DingTalkWebhook) {
    $DingTalkWebhook = Read-EnvVarFromDotEnv -Key "DINGTALK_WEBHOOK"
}

$lastAlertAt = Get-Date "2000-01-01"
$wasHealthy = $false
Write-MonitorLog "系统监控已启动。interval=${CheckIntervalSeconds}s stale=${HeartbeatStaleSeconds}s cooldown=${AlertCooldownSeconds}s"

while ($true) {
    $health = Get-SystemHealth
    if ($health.IsHealthy) {
        if (-not $wasHealthy) {
            $msg = "【系统恢复】服务已恢复正常。"
            Write-MonitorLog $msg
            if (-not $DisableDingTalk -and $DingTalkWebhook) {
                [void](Send-DingTalkText -Webhook $DingTalkWebhook -Text "【system_monitor】$msg")
            }
        }
        $wasHealthy = $true
    } else {
        $now = Get-Date
        $elapsed = ($now - $lastAlertAt).TotalSeconds
        if ((-not $wasHealthy) -and $elapsed -lt $AlertCooldownSeconds) {
            Write-MonitorLog "UNHEALTHY (cooldown): $($health.Reason)"
        } else {
            $msg = "【系统告警】服务异常。原因：$($health.Reason)"
            Write-MonitorLog $msg
            if (-not $DisableDingTalk -and $DingTalkWebhook) {
                $ok = Send-DingTalkText -Webhook $DingTalkWebhook -Text "【system_monitor】$msg"
                if (-not $ok) {
                    Write-MonitorLog "DingTalk alert send failed."
                }
            }
            $lastAlertAt = $now
        }
        $wasHealthy = $false
    }

    if ($Once) {
        break
    }
    Start-Sleep -Seconds $CheckIntervalSeconds
}
