$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

$python = Get-Command python -ErrorAction SilentlyContinue
if ($python) {
    & python desktop_app.py
    exit $LASTEXITCODE
}

$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) {
    & py -3 desktop_app.py
    exit $LASTEXITCODE
}

throw "python or py was not found in PATH."
