param(
    [Parameter(Mandatory = $true)]
    [string]$ImagePath,
    [string]$ShortcutPath = "$env:USERPROFILE\Desktop\Web3助手-一键打开.lnk",
    [string]$CmdPath = "$env:USERPROFILE\Desktop\Web3助手-一键打开.cmd",
    [string]$IconOutPath = "$PSScriptRoot\app_icon.ico"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ImagePath)) {
    throw "Image file not found: $ImagePath"
}
if (-not (Test-Path $CmdPath)) {
    throw "Launcher cmd not found: $CmdPath"
}

Add-Type -AssemblyName System.Drawing

$img = [System.Drawing.Bitmap]::FromFile($ImagePath)
try {
    $hIcon = $img.GetHicon()
    $icon = [System.Drawing.Icon]::FromHandle($hIcon)
    try {
        $dir = Split-Path -Parent $IconOutPath
        if ($dir -and -not (Test-Path $dir)) {
            New-Item -ItemType Directory -Path $dir | Out-Null
        }
        $fs = [System.IO.File]::Open($IconOutPath, [System.IO.FileMode]::Create)
        try {
            $icon.Save($fs)
        } finally {
            $fs.Close()
        }
    } finally {
        $icon.Dispose()
    }
} finally {
    $img.Dispose()
}

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($ShortcutPath)
$shortcut.TargetPath = $CmdPath
$shortcut.WorkingDirectory = Split-Path -Parent $CmdPath
$shortcut.IconLocation = $IconOutPath
$shortcut.Save()

Write-Host "[DONE] Shortcut updated: $ShortcutPath"
Write-Host "[DONE] Icon file: $IconOutPath"
