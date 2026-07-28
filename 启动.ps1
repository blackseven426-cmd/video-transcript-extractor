# AI HUB - PowerShell launcher
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AppDir

$Port = if ($env:APP_PORT) { [int]$env:APP_PORT } else { 5678 }
$HostName = if ($env:APP_HOST) { $env:APP_HOST } else { "127.0.0.1" }
$OpenUrl = "http://localhost:$Port"

# 读取 .env（密钥放这里，已被 .gitignore 忽略）
$EnvFile = Join-Path $AppDir ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
            $k, $v = $line.Split("=", 2)
            $k = $k.Trim(); $v = $v.Trim()
            if (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'"))) {
                $v = $v.Substring(1, $v.Length - 2)
            }
            if (-not [Environment]::GetEnvironmentVariable($k, "Process")) {
                Set-Item "Env:$k" $v
            }
        }
    }
}

# 非密钥的默认值
if (-not $env:ENABLE_DEEPSEEK)   { $env:ENABLE_DEEPSEEK = "1" }
if (-not $env:SCRIPT_GEN_MODEL)  { $env:SCRIPT_GEN_MODEL = "deepseek-v4-pro" }

if (-not $env:DEEPSEEK_API_KEY) {
    Write-Host "未检测到 DEEPSEEK_API_KEY，请复制 .env.example 为 .env 并填入密钥。AI 功能将不可用。" -ForegroundColor Yellow
}

# Stop the old process that is listening on this port.
Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

# Open the local browser after the server starts.
Start-Job -ArgumentList $OpenUrl { param($Url) Start-Sleep 4; Start-Process $Url } | Out-Null

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "AI HUB started: $OpenUrl" -ForegroundColor Green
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

$PythonExe = Join-Path $AppDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Write-Host "未找到 .venv。请先运行：python -m venv .venv；然后运行 .\.venv\Scripts\python.exe -m pip install -r requirements.txt" -ForegroundColor Red
    exit 1
}

& $PythonExe app.py
