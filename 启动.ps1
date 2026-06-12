# Video transcript platform - PowerShell launcher
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

$Port = if ($env:APP_PORT) { [int]$env:APP_PORT } else { 5678 }
$HostName = if ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$OpenUrl = "http://localhost:$Port"

if (-not $env:DEEPSEEK_API_KEY) {
    $env:DEEPSEEK_API_KEY = "REDACTED_DEEPSEEK_API_KEY"
}

if (-not $env:ENABLE_DEEPSEEK) {
    $env:ENABLE_DEEPSEEK = "1"
}

# Script generation (tab "脚本生成"): pro model by default.
# Set SCRIPT_GEN_API_KEY below to use a separate key; falls back to DEEPSEEK_API_KEY.
if (-not $env:SCRIPT_GEN_MODEL) {
    $env:SCRIPT_GEN_MODEL = "deepseek-v4-pro"
}
# if (-not $env:SCRIPT_GEN_API_KEY) {
#     $env:SCRIPT_GEN_API_KEY = "sk-xxxx"
# }

if (-not $env:YGJ_TOKEN) {
    $env:YGJ_TOKEN = "REDACTED_YGJ_TOKEN"
}

# Stop the old process that is listening on this port.
Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

# Open the local browser after the server starts.
Start-Job -ArgumentList $OpenUrl { param($Url) Start-Sleep 4; Start-Process $Url } | Out-Null

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "Video transcript platform started: $OpenUrl" -ForegroundColor Green
if ($env:ENABLE_DEEPSEEK -eq "1") {
    Write-Host "DeepSeek: enabled. DEEPSEEK_API_KEY is required for AI features." -ForegroundColor Green
} else {
    Write-Host "DeepSeek: disabled." -ForegroundColor Yellow
}
if ($HostName -eq "0.0.0.0") {
    Write-Host "LAN URL: http://YOUR-PC-IP:$Port" -ForegroundColor Green
}
Write-Host "Stop server: press Ctrl+C or close this window." -ForegroundColor Yellow
Write-Host "============================================" -ForegroundColor Cyan

python app.py
