[CmdletBinding()]
param(
    [string]$AppDir = (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
)

$ErrorActionPreference = "Stop"
$AppDir = [System.IO.Path]::GetFullPath($AppDir)
$PythonExe = Join-Path $AppDir ".venv\Scripts\python.exe"
$DetectorScript = Join-Path $AppDir "scripts\visual_review_audio_detector.py"
$ModelDir = Join-Path $AppDir "third_party\aasist"
$EnvFile = Join-Path $AppDir ".env"

if (-not (Test-Path $PythonExe)) {
    throw "Missing $PythonExe. Create .venv and install requirements.txt first."
}
if (-not (Test-Path $DetectorScript)) {
    throw "Missing $DetectorScript. Copy the updated scripts directory first."
}
if (-not (Test-Path (Join-Path $ModelDir "AASIST-L.pth"))) {
    throw "Missing $ModelDir. Copy the updated third_party directory first."
}

$PythonBits = & $PythonExe -c "import struct; print(struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0 -or "$PythonBits".Trim() -ne "64") {
    throw "Visual audio screening requires 64-bit Python."
}

Write-Host "[1/4] Installing CPU audio-model dependencies..." -ForegroundColor Cyan
& $PythonExe -c "import numpy, torch; v=tuple(int(x) for x in torch.__version__.split('+')[0].split('.')[:2]); print('numpy', numpy.__version__, 'torch', torch.__version__); raise SystemExit(0 if v >= (2, 2) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $PythonExe -m pip install "numpy>=1.26"
    if ($LASTEXITCODE -ne 0) { throw "Failed to install numpy." }
    & $PythonExe -m pip install "torch>=2.2" --index-url https://download.pytorch.org/whl/cpu
    if ($LASTEXITCODE -ne 0) { throw "Failed to install the CPU build of torch." }
}

$Files = @(
    @{ Name = "AASIST.py"; Sha256 = "9e0d3e80937dd0577beea7883098465a479da23a198ebc0d712abcc59b0bec50" },
    @{ Name = "AASIST-L.pth"; Sha256 = "814331d088032bb4c3fa61cc014789eadeed464209dd094ab3a2dd6ffbdce27a" },
    @{ Name = "AASIST-L.conf"; Sha256 = "f1ebeda0eb7e8acd51578b16837f0ccb26c3f4a443ff1765634f6f8904343d3c" },
    @{ Name = "LICENSE"; Sha256 = "da2e79b8592d166ef505224300968b80ebe1e4c217c43b94a5ec627d81cd4142" }
)

Write-Host "[2/4] Verifying the bundled AASIST-L model..." -ForegroundColor Cyan
foreach ($File in $Files) {
    $ModelFile = Join-Path $ModelDir $File.Name
    if (-not (Test-Path $ModelFile)) { throw "Missing model file: $ModelFile" }
    $ActualHash = (Get-FileHash $ModelFile -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($ActualHash -ne $File.Sha256) {
        throw "$($File.Name) failed verification. Copy the complete update again."
    }
    Write-Host "  Verified: $($File.Name)"
}

Write-Host "[3/4] Running the model self-test..." -ForegroundColor Cyan
& $PythonExe $DetectorScript --self-test
if ($LASTEXITCODE -ne 0) { throw "AASIST-L model self-test failed." }

if (-not (Test-Path $EnvFile)) {
    $EnvExample = Join-Path $AppDir ".env.example"
    if (-not (Test-Path $EnvExample)) { throw "Missing .env and .env.example." }
    Copy-Item $EnvExample $EnvFile
}
$BackupFile = "$EnvFile.audio-review.bak"
if (-not (Test-Path $BackupFile)) {
    Copy-Item $EnvFile $BackupFile
}

$CommandValue = "'`"$PythonExe`" `"$DetectorScript`" `"{audio}`"'"
$EnvContent = [string](Get-Content $EnvFile -Raw)
$EnvLine = "VISUAL_REVIEW_AUDIO_COMMAND=$CommandValue"
$EnvPattern = "(?m)^[ \t]*VISUAL_REVIEW_AUDIO_COMMAND=.*$"
$EnvRegex = [regex]::new($EnvPattern)
if ($EnvRegex.IsMatch($EnvContent)) {
    $EnvContent = $EnvRegex.Replace($EnvContent, $EnvLine, 1)
} else {
    $EnvContent = $EnvContent.TrimEnd() + "`r`n" + $EnvLine + "`r`n"
}
Set-Content -Path $EnvFile -Value $EnvContent -Encoding UTF8

Write-Host "[4/4] Configuration complete." -ForegroundColor Green
Write-Host "Saved: $EnvLine"
Write-Host "Restart AI HUB. Audio screening starts after visual screening completes." -ForegroundColor Green
