param(
    [string]$ExePath = "$PSScriptRoot\dist\Web3AIAgentDesktop.exe",
    [string]$ShortcutPath = "",
    [string]$IconPath = "$PSScriptRoot\app_icon.ico"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ExePath)) {
    throw "Missing EXE: $ExePath"
}
if (-not (Test-Path $IconPath)) {
    throw "Missing icon: $IconPath"
}

$desktop = Join-Path $env:USERPROFILE "Desktop"
if ([string]::IsNullOrWhiteSpace($ShortcutPath)) {
    $preferred = Join-Path $desktop "Web3助手-一键打开.lnk"
    if (Test-Path $preferred) {
        $ShortcutPath = $preferred
    } else {
        $ShortcutPath = Join-Path $desktop "Web3AIAgent.lnk"
    }
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $ExePath
$shortcut.WorkingDirectory = Split-Path -Parent $ExePath
$shortcut.IconLocation = "$IconPath,0"
$shortcut.Save()

ie4uinit.exe -ClearIconCache | Out-Null
ie4uinit.exe -show | Out-Null

Write-Host "[DONE] Desktop shortcut installed: $ShortcutPath"
