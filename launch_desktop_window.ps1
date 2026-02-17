param(
    [string]$Url = "http://localhost:8501",
    [switch]$SkipStart
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

if (-not $SkipStart) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root "start_all.ps1")
}

Start-Sleep -Seconds 2

function Open-AppWindow {
    param(
        [string]$BrowserExe,
        [string[]]$ExtraArgs
    )
    if (-not $BrowserExe) { return $false }
    try {
        $cmd = Get-Command $BrowserExe -ErrorAction SilentlyContinue
        if (-not $cmd) { return $false }
        Start-Process -FilePath $cmd.Source -ArgumentList (@("--app=$Url") + $ExtraArgs)
        return $true
    } catch {
        return $false
    }
}

# Prefer Edge on Windows, fallback Chrome, then default browser.
if (Open-AppWindow -BrowserExe "msedge" -ExtraArgs @("--new-window")) { exit 0 }
if (Open-AppWindow -BrowserExe "chrome" -ExtraArgs @("--new-window")) { exit 0 }

Start-Process $Url
