param(
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root
$notifyScript = Join-Path $Root "send_dingtalk_notify.ps1"

$RunDir = Join-Path $Root ".run"
if (-not (Test-Path $RunDir)) {
    New-Item -ItemType Directory -Path $RunDir | Out-Null
}

function Resolve-PythonCommand {
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) {
        return @{ File = "python"; Prefix = @() }
    }

    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        return @{ File = "py"; Prefix = @("-3") }
    }

    throw "python or py was not found in PATH."
}

function Test-ProcessAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

function Get-AlivePidFromFile {
    param([string]$PidFilePath)
    if (-not (Test-Path $PidFilePath)) { return 0 }
    $raw = (Get-Content -Path $PidFilePath -Raw).Trim()
    $procPid = 0
    [void][int]::TryParse($raw, [ref]$procPid)
    if (Test-ProcessAlive -ProcessId $procPid) {
        return $procPid
    }
    return 0
}

function Start-ManagedProcess {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$StdOutPath,
        [string]$StdErrPath
    )

    $pidFile = Join-Path $RunDir "${Name}.pid"
    if (Test-Path $pidFile) {
        $existingPidRaw = (Get-Content -Path $pidFile -Raw).Trim()
        $existingPid = 0
        [void][int]::TryParse($existingPidRaw, [ref]$existingPid)
        if (Test-ProcessAlive -ProcessId $existingPid) {
            Write-Host "[SKIP] $Name is already running. PID=$existingPid"
            return @{
                Name = $Name
                Pid = $existingPid
                Started = $false
            }
        }
        Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
    }

    if ($CheckOnly) {
        Write-Host "[CHECK] $Name command: $FilePath $($Arguments -join ' ')"
        return @{
            Name = $Name
            Pid = 0
            Started = $false
        }
    }

    $proc = Start-Process `
        -FilePath $FilePath `
        -ArgumentList $Arguments `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $StdOutPath `
        -RedirectStandardError $StdErrPath `
        -PassThru

    Set-Content -Path $pidFile -Value $proc.Id -Encoding ascii
    Write-Host "[OK] $Name started. PID=$($proc.Id)"
    return @{
        Name = $Name
        Pid = $proc.Id
        Started = $true
    }
}

function Start-ManagedProcessNoWindowStyle {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$StdOutPath,
        [string]$StdErrPath
    )

    $pidFile = Join-Path $RunDir "${Name}.pid"
    if ($Name -eq "dingtalk_listener") {
        $watchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
        $watchdogPid = Get-AlivePidFromFile -PidFilePath $watchdogPidFile
        if ($watchdogPid -gt 0) {
            Set-Content -Path $pidFile -Value $watchdogPid -Encoding ascii
            Write-Host "[SKIP] $Name watchdog is already running. PID=$watchdogPid"
            return @{
                Name = $Name
                Pid = $watchdogPid
                Started = $false
            }
        }
    }

    if (Test-Path $pidFile) {
        $existingPidRaw = (Get-Content -Path $pidFile -Raw).Trim()
        $existingPid = 0
        [void][int]::TryParse($existingPidRaw, [ref]$existingPid)
        if (Test-ProcessAlive -ProcessId $existingPid) {
            Write-Host "[SKIP] $Name is already running. PID=$existingPid"
            return @{
                Name = $Name
                Pid = $existingPid
                Started = $false
            }
        }
        Remove-Item -Path $pidFile -Force -ErrorAction SilentlyContinue
    }

    if ($CheckOnly) {
        Write-Host "[CHECK] $Name command: $FilePath $($Arguments -join ' ')"
        return @{
            Name = $Name
            Pid = 0
            Started = $false
        }
    }

    $proc = Start-Process `
        -FilePath $FilePath `
        -ArgumentList $Arguments `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $StdOutPath `
        -RedirectStandardError $StdErrPath `
        -PassThru

    $effectivePid = $proc.Id
    if ($Name -eq "dingtalk_listener") {
        Start-Sleep -Milliseconds 400
        $watchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
        $watchdogPid = Get-AlivePidFromFile -PidFilePath $watchdogPidFile
        if ($watchdogPid -gt 0) {
            $effectivePid = $watchdogPid
        }
    }
    Set-Content -Path $pidFile -Value $effectivePid -Encoding ascii
    Write-Host "[OK] $Name started. PID=$effectivePid"
    return @{
        Name = $Name
        Pid = $effectivePid
        Started = $true
    }
}

function Wait-ProcessAlive {
    param(
        [int]$ProcessId,
        [int]$TimeoutSeconds = 5
    )
    if ($ProcessId -le 0) { return $false }
    for ($i = 0; $i -lt $TimeoutSeconds; $i++) {
        if (Test-ProcessAlive -ProcessId $ProcessId) {
            return $true
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Test-TcpPortOpen {
    param(
        [string]$HostName,
        [int]$Port,
        [int]$TimeoutMs = 1000
    )
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if (-not $ok) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Wait-TcpPortOpen {
    param(
        [string]$HostName,
        [int]$Port,
        [int]$TimeoutSeconds = 20
    )
    for ($i = 0; $i -lt $TimeoutSeconds; $i++) {
        if (Test-TcpPortOpen -HostName $HostName -Port $Port) {
            return $true
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Wait-DingTalkListenerChild {
    param(
        [int]$TimeoutSeconds = 15
    )
    $childPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"
    for ($i = 0; $i -lt $TimeoutSeconds; $i++) {
        if (Test-Path $childPidFile) {
            $raw = (Get-Content -Path $childPidFile -Raw).Trim()
            $childPid = 0
            [void][int]::TryParse($raw, [ref]$childPid)
            if (Test-ProcessAlive -ProcessId $childPid) {
                return $true
            }
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Wait-WorkerHeartbeatFresh {
    param(
        [int]$TimeoutSeconds = 20,
        [int]$StaleSeconds = 180
    )
    $heartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
    for ($i = 0; $i -lt $TimeoutSeconds; $i++) {
        if (Test-Path $heartbeatFile) {
            try {
                $hb = Get-Content -Path $heartbeatFile -Raw | ConvertFrom-Json
                $hbTime = [DateTimeOffset]::Parse($hb.updated_at).UtcDateTime
                $now = (Get-Date).ToUniversalTime()
                $age = ($now - $hbTime).TotalSeconds
                $hbPid = 0
                [void][int]::TryParse([string]$hb.pid, [ref]$hbPid)
                if ($age -le $StaleSeconds -and (Test-ProcessAlive -ProcessId $hbPid)) {
                    Set-Content -Path (Join-Path $RunDir "worker.pid") -Value $hbPid -Encoding ascii
                    return $true
                }
            } catch {}
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Test-WorkerHeartbeatFresh {
    param([int]$StaleSeconds = 180)
    $heartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
    if (-not (Test-Path $heartbeatFile)) { return $false }
    try {
        $hb = Get-Content -Path $heartbeatFile -Raw | ConvertFrom-Json
        $hbTime = [DateTimeOffset]::Parse($hb.updated_at).UtcDateTime
        $now = (Get-Date).ToUniversalTime()
        $age = ($now - $hbTime).TotalSeconds
        $hbPid = 0
        [void][int]::TryParse([string]$hb.pid, [ref]$hbPid)
        return ($age -le $StaleSeconds -and (Test-ProcessAlive -ProcessId $hbPid))
    } catch {
        return $false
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

function Sync-RuntimePidFiles {
    $workerPidFile = Join-Path $RunDir "worker.pid"
    $heartbeatFile = Join-Path $RunDir "worker_heartbeat.json"
    if (Test-Path $heartbeatFile) {
        try {
            $hb = Get-Content -Path $heartbeatFile -Raw | ConvertFrom-Json
            $hbPid = 0
            [void][int]::TryParse([string]$hb.pid, [ref]$hbPid)
            if (Test-ProcessAlive -ProcessId $hbPid) {
                Set-Content -Path $workerPidFile -Value $hbPid -Encoding ascii
            }
        } catch {}
    }

    $streamlitPidFile = Join-Path $RunDir "streamlit.pid"
    $streamlitPid = Get-ListeningPidByPort -Port 8501
    if (Test-ProcessAlive -ProcessId $streamlitPid) {
        Set-Content -Path $streamlitPidFile -Value $streamlitPid -Encoding ascii
    }

    $watchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
    $listenerPidFile = Join-Path $RunDir "dingtalk_listener.pid"
    $watchdogPid = Get-AlivePidFromFile -PidFilePath $watchdogPidFile
    if ($watchdogPid -gt 0) {
        Set-Content -Path $listenerPidFile -Value $watchdogPid -Encoding ascii
    }
}

$pythonCmd = Resolve-PythonCommand
Sync-RuntimePidFiles

$streamlitArgs = @()
$streamlitArgs += $pythonCmd.Prefix
$streamlitArgs += @(
    "-m", "streamlit", "run", "app_frontend.py",
    "--server.address", "0.0.0.0",
    "--server.port", "8501"
)

$workerArgs = @()
$workerArgs += $pythonCmd.Prefix
$workerArgs += @("-u", "backend_worker.py")

$dingtalkRunner = Join-Path $Root "run_dingtalk_listener.ps1"
$dingtalkArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $dingtalkRunner)
$workerMonitorRunner = Join-Path $Root "monitor_worker.ps1"
$workerMonitorArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $workerMonitorRunner)

$streamlitState = Start-ManagedProcess -Name "streamlit" -FilePath $pythonCmd.File -Arguments $streamlitArgs -StdOutPath (Join-Path $Root "streamlit.out.log") -StdErrPath (Join-Path $Root "streamlit.err.log")
$workerState = Start-ManagedProcess -Name "worker" -FilePath $pythonCmd.File -Arguments $workerArgs -StdOutPath (Join-Path $Root "worker.out.log") -StdErrPath (Join-Path $Root "worker.err.log")
$dingtalkState = Start-ManagedProcessNoWindowStyle -Name "dingtalk_listener" -FilePath "powershell" -Arguments $dingtalkArgs -StdOutPath (Join-Path $Root "dingtalk_listener.out.log") -StdErrPath (Join-Path $Root "dingtalk_listener.err.log")
$workerMonitorState = Start-ManagedProcessNoWindowStyle -Name "worker_monitor" -FilePath "powershell" -Arguments $workerMonitorArgs -StdOutPath (Join-Path $Root "monitor_worker.out.log") -StdErrPath (Join-Path $Root "monitor_worker.err.log")

if ($CheckOnly) {
    Write-Host "[DONE] Check finished."
} else {
    $failures = @()

    if (-not (Wait-ProcessAlive -ProcessId $streamlitState.Pid -TimeoutSeconds 8)) {
        $failures += "streamlit process not alive. PID=$($streamlitState.Pid)"
    }
    if (-not (Wait-TcpPortOpen -HostName "127.0.0.1" -Port 8501 -TimeoutSeconds 25)) {
        $failures += "streamlit port 8501 is not reachable."
    }

    if (-not (Wait-WorkerHeartbeatFresh -TimeoutSeconds 25 -StaleSeconds 180)) {
        $failures += "worker heartbeat is not fresh or pid not alive."
    }

    if (-not (Wait-DingTalkListenerChild -TimeoutSeconds 20)) {
        Write-Host "[WARN] dingtalk child not detected, retrying listener once..."
        $dingtalkPidFile = Join-Path $RunDir "dingtalk_listener.pid"
        $watchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
        $childPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"
        foreach ($f in @($childPidFile, $watchdogPidFile, $dingtalkPidFile)) {
            if (Test-Path $f) {
                $raw = (Get-Content -Path $f -Raw).Trim()
                $procPid = 0
                [void][int]::TryParse($raw, [ref]$procPid)
                if (Test-ProcessAlive -ProcessId $procPid) {
                    Stop-Process -Id $procPid -Force -ErrorAction SilentlyContinue
                }
                Remove-Item -Path $f -Force -ErrorAction SilentlyContinue
            }
        }
        $dingtalkState = Start-ManagedProcessNoWindowStyle -Name "dingtalk_listener" -FilePath "powershell" -Arguments $dingtalkArgs -StdOutPath (Join-Path $Root "dingtalk_listener.out.log") -StdErrPath (Join-Path $Root "dingtalk_listener.err.log")
        if (-not (Wait-DingTalkListenerChild -TimeoutSeconds 20)) {
            $failures += "dingtalk_command_listener.py child process not detected after retry."
        }
    }
    if (-not (Wait-ProcessAlive -ProcessId $workerMonitorState.Pid -TimeoutSeconds 8)) {
        $failures += "worker_monitor process not alive. PID=$($workerMonitorState.Pid)"
    }

    if ($failures.Count -gt 0) {
        Write-Host "[FAIL] One-click start health check failed:"
        foreach ($f in $failures) {
            Write-Host "  - $f"
        }
        Write-Host "  Check logs: streamlit.err.log, worker.err.log, dingtalk_listener.err.log, monitor_worker.err.log"
        if (Test-Path $notifyScript) {
            $hostName = [System.Net.Dns]::GetHostName()
            $msg = "【系统通知】$hostName 启动失败，请检查服务日志。"
            powershell -NoProfile -ExecutionPolicy Bypass -File $notifyScript -Message $msg -Silent | Out-Null
        }
        exit 1
    }

    Start-Sleep -Seconds 3
    if (-not (Test-TcpPortOpen -HostName "127.0.0.1" -Port 8501)) {
        Write-Host "[FAIL] delayed recheck failed: streamlit port 8501 unreachable."
        exit 1
    }
    if (-not (Test-WorkerHeartbeatFresh -StaleSeconds 180)) {
        Write-Host "[FAIL] delayed recheck failed: worker heartbeat not fresh."
        exit 1
    }
    if (-not (Wait-DingTalkListenerChild -TimeoutSeconds 3)) {
        Write-Host "[FAIL] delayed recheck failed: dingtalk listener child not alive."
        exit 1
    }

    Write-Host "[HEALTH] All managed services look healthy."
    Write-Host "[DONE] One-click start finished."
    if (Test-Path $notifyScript) {
        $hostName = [System.Net.Dns]::GetHostName()
        $msg = "【系统通知】$hostName 启动成功。"
        powershell -NoProfile -ExecutionPolicy Bypass -File $notifyScript -Message $msg -Silent | Out-Null
    }
}
