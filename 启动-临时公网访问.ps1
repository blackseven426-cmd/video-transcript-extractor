# AI HUB - Cloudflare 临时公网访问（Quick Tunnel）
# 仅转发本机 127.0.0.1:5678；关闭此窗口后临时地址立即失效。
$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$EnvFile = Join-Path $AppDir ".env"
$AppUrl = "http://127.0.0.1:5678"

if (-not (Test-Path $EnvFile)) {
    Write-Host "未找到 .env。临时公网访问必须先完成安全配置。" -ForegroundColor Red
    exit 1
}

$settings = @{}
Get-Content $EnvFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $key, $value = $line.Split("=", 2)
        $key = $key.Trim()
        $value = $value.Trim()
        if (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'"))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $settings[$key] = $value
    }
}

function Require-Setting($Key, $Expected) {
    if ($settings[$Key] -ne $Expected) {
        Write-Host "拒绝启动：.env 必须设置 $Key=$Expected" -ForegroundColor Red
        exit 1
    }
}

Require-Setting "APP_HOST" "127.0.0.1"
Require-Setting "PUBLIC_TRIAL_MODE" "1"
Require-Setting "SESSION_COOKIE_SECURE" "1"
Require-Setting "TRUST_PROXY_HEADERS" "1"

if (-not $settings["APP_SECRET"] -or $settings["APP_SECRET"].Length -lt 32) {
    Write-Host "拒绝启动：APP_SECRET 必须设置为至少 32 个字符的随机值。" -ForegroundColor Red
    exit 1
}

try {
    Invoke-WebRequest -UseBasicParsing -Uri $AppUrl -TimeoutSec 5 | Out-Null
} catch {
    Write-Host "AI HUB 未在 $AppUrl 运行。请先重启并保持 .\启动.ps1 运行。" -ForegroundColor Red
    exit 1
}

$cloudflared = Get-Command "cloudflared.exe" -ErrorAction SilentlyContinue
if (-not $cloudflared) { $cloudflared = Get-Command "cloudflared" -ErrorAction SilentlyContinue }
if (-not $cloudflared) {
    Write-Host "未检测到 cloudflared。请以管理员 PowerShell 执行：" -ForegroundColor Yellow
    Write-Host "winget install --id Cloudflare.cloudflared --exact --accept-package-agreements --accept-source-agreements" -ForegroundColor Cyan
    Write-Host "安装完成后重新打开 PowerShell，再运行本脚本。" -ForegroundColor Yellow
    exit 1
}

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "AI HUB 临时公网访问即将启动" -ForegroundColor Green
Write-Host "仅转发：$AppUrl" -ForegroundColor Green
Write-Host "请只将随后出现的 https://*.trycloudflare.com 地址发给授权人员。" -ForegroundColor Yellow
Write-Host "关闭本窗口，公网入口立即关闭；不会开放 Windows 防火墙或路由器端口。" -ForegroundColor Yellow
Write-Host "============================================" -ForegroundColor Cyan

& $cloudflared.Path tunnel --url $AppUrl
