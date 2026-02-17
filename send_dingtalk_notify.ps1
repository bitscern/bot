param(
    [Parameter(Mandatory = $true)]
    [string]$Message,
    [string]$Webhook = "",
    [string]$Secret = "",
    [switch]$Silent
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -Path $Root

function Read-EnvVarFromDotEnv {
    param([string]$Key)
    $envPath = Join-Path $Root ".env"
    if (-not (Test-Path $envPath)) { return "" }
    foreach ($line in Get-Content -Path $envPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
        if ($trimmed.StartsWith("export ")) {
            $trimmed = $trimmed.Substring(7).Trim()
        }
        if ($trimmed -notmatch "=") { continue }
        $parts = $trimmed.Split("=", 2)
        $k = $parts[0].Trim()
        $v = $parts[1].Trim()
        if ($k -ne $Key) { continue }
        if ($v.Length -ge 2 -and (($v.StartsWith("'") -and $v.EndsWith("'")) -or ($v.StartsWith('"') -and $v.EndsWith('"')))) {
            $v = $v.Substring(1, $v.Length - 2)
        }
        return $v
    }
    return ""
}

function Build-SignedWebhook {
    param(
        [string]$BaseWebhook,
        [string]$SignSecret
    )
    if (-not $SignSecret) {
        return $BaseWebhook
    }
    $timestamp = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    $stringToSign = "$timestamp`n$SignSecret"
    $hmac = New-Object System.Security.Cryptography.HMACSHA256
    $hmac.Key = [Text.Encoding]::UTF8.GetBytes($SignSecret)
    $hashBytes = $hmac.ComputeHash([Text.Encoding]::UTF8.GetBytes($stringToSign))
    $sign = [Convert]::ToBase64String($hashBytes)
    $signEscaped = [uri]::EscapeDataString($sign)
    $sep = "?"
    if ($BaseWebhook.Contains("?")) { $sep = "&" }
    return "${BaseWebhook}${sep}timestamp=$timestamp&sign=$signEscaped"
}

if (-not $Webhook) {
    $Webhook = $env:DINGTALK_WEBHOOK
}
if (-not $Webhook) {
    $Webhook = Read-EnvVarFromDotEnv -Key "DINGTALK_WEBHOOK"
}
if (-not $Secret) {
    $Secret = $env:DINGTALK_SECRET
}
if (-not $Secret) {
    $Secret = Read-EnvVarFromDotEnv -Key "DINGTALK_SECRET"
}

if (-not $Webhook) {
    if (-not $Silent) { Write-Host "[WARN] DINGTALK_WEBHOOK not configured." }
    exit 1
}

$proxy = $env:HTTPS_PROXY
if (-not $proxy) { $proxy = $env:HTTP_PROXY }
if (-not $proxy) {
    $proxy = Read-EnvVarFromDotEnv -Key "HTTPS_PROXY"
}
if (-not $proxy) {
    $proxy = Read-EnvVarFromDotEnv -Key "HTTP_PROXY"
}

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {
}

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($pythonCmd) {
    $env:DT_WEBHOOK = $Webhook
    $env:DT_SECRET = $Secret
    $env:DT_MESSAGE = $Message
    $env:DT_PROXY = $proxy
    @'
import os
import sys
import time
import hmac
import base64
import hashlib
import urllib.parse
import requests

webhook = os.environ.get("DT_WEBHOOK", "").strip()
secret = os.environ.get("DT_SECRET", "").strip()
message = os.environ.get("DT_MESSAGE", "")
proxy = os.environ.get("DT_PROXY", "").strip()

if not webhook:
    print("[FAIL] missing webhook")
    sys.exit(1)

def signed_url(base, sec):
    if not sec:
        return base
    ts = str(int(time.time() * 1000))
    to_sign = f"{ts}\n{sec}".encode("utf-8")
    sign = base64.b64encode(hmac.new(sec.encode("utf-8"), to_sign, hashlib.sha256).digest()).decode("utf-8")
    sign = urllib.parse.quote_plus(sign)
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}timestamp={ts}&sign={sign}"

url = signed_url(webhook, secret)
payload = {"msgtype": "text", "text": {"content": message}}

def do_post(use_proxy):
    proxies = None
    if use_proxy and proxy:
        proxies = {"http": proxy, "https": proxy}
    r = requests.post(url, json=payload, timeout=12, proxies=proxies)
    try:
        j = r.json()
    except Exception:
        j = {"raw": r.text[:200]}
    return r.status_code, j

try:
    status, data = do_post(True)
    if status == 200 and int(data.get("errcode", -1)) == 0:
        print("[OK] DingTalk notified (python).")
        sys.exit(0)
    status2, data2 = do_post(False)
    if status2 == 200 and int(data2.get("errcode", -1)) == 0:
        print("[OK] DingTalk notified (python direct fallback).")
        sys.exit(0)
    print(f"[FAIL] DingTalk notify failed: proxy={status}/{data}; direct={status2}/{data2}")
    sys.exit(1)
except Exception as e:
    print(f"[FAIL] DingTalk notify exception: {e}")
    sys.exit(1)
'@ | python -
    $code = $LASTEXITCODE
    Remove-Item Env:\DT_WEBHOOK -ErrorAction SilentlyContinue
    Remove-Item Env:\DT_SECRET -ErrorAction SilentlyContinue
    Remove-Item Env:\DT_MESSAGE -ErrorAction SilentlyContinue
    Remove-Item Env:\DT_PROXY -ErrorAction SilentlyContinue
    if ($code -eq 0) { exit 0 }
}

$targetWebhook = Build-SignedWebhook -BaseWebhook $Webhook -SignSecret $Secret
$body = @{
    msgtype = "text"
    text = @{
        content = $Message
    }
} | ConvertTo-Json -Depth 5
try {
    $resp = Invoke-RestMethod -Method Post -Uri $targetWebhook -ContentType "application/json" -Body $body -TimeoutSec 12
    if ($null -ne $resp -and $resp.errcode -eq 0) {
        if (-not $Silent) { Write-Host "[OK] DingTalk notified (powershell fallback)." }
        exit 0
    }
    if (-not $Silent) { Write-Host ("[FAIL] DingTalk notify failed (powershell fallback): " + ($resp | ConvertTo-Json -Compress)) }
    exit 1
} catch {
    if (-not $Silent) { Write-Host "[FAIL] DingTalk notify exception (powershell fallback): $($_.Exception.Message)" }
    exit 1
}
