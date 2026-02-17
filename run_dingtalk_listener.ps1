$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root
$RunDir = Join-Path $Root ".run"
if (-not (Test-Path $RunDir)) {
    New-Item -ItemType Directory -Path $RunDir | Out-Null
}
$WatchdogPidFile = Join-Path $RunDir "dingtalk_watchdog.pid"
$ChildPidFile = Join-Path $RunDir "dingtalk_listener_child.pid"
function Write-Log {
    param([string]$Message)
    $line = "$([DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss')) $Message"
    Write-Host $line
}

function Test-Alive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return [bool](Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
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

$pythonCmd = Resolve-PythonCommand

if (Test-Path $WatchdogPidFile) {
    $raw = (Get-Content -Path $WatchdogPidFile -Raw).Trim()
    $oldPid = 0
    [void][int]::TryParse($raw, [ref]$oldPid)
    if (Test-Alive -ProcessId $oldPid) {
        Write-Log "[WATCHDOG] already running, pid=$oldPid; exit current instance."
        exit 0
    }
}
Set-Content -Path $WatchdogPidFile -Value $PID -Encoding ascii
Write-Log "[WATCHDOG] started, pid=$PID"

while ($true) {
    try {
        Write-Log "[WATCHDOG] starting dingtalk_command_listener.py"
        $args = @()
        $args += $pythonCmd.Prefix
        $args += @("dingtalk_command_listener.py")
        $child = Start-Process `
            -FilePath $pythonCmd.File `
            -ArgumentList $args `
            -WorkingDirectory $Root `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $Root "dingtalk_listener.out.log") `
            -RedirectStandardError (Join-Path $Root "dingtalk_listener.err.log") `
            -PassThru
        Set-Content -Path $ChildPidFile -Value $child.Id -Encoding ascii
        Write-Log "[WATCHDOG] listener child pid=$($child.Id)"
        Wait-Process -Id $child.Id -ErrorAction SilentlyContinue
        Remove-Item -Path $ChildPidFile -Force -ErrorAction SilentlyContinue
        $child.Refresh()
        $code = $child.ExitCode
        Write-Log "[WATCHDOG] listener exited with code=$code, restart in 3s"
    } catch {
        $msg = "[WATCHDOG] listener crashed: $($_.Exception.Message), restart in 3s"
        Write-Log $msg
        Remove-Item -Path $ChildPidFile -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 3
}
