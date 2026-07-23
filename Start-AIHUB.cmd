@echo off
setlocal
cd /d "%~dp0"
title AI HUB

echo Starting AI HUB...
for %%F in ("%~dp0*.ps1") do (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%%~fF"
  goto :done
)

echo No PowerShell launcher was found in this folder.

:done
echo.
echo AI HUB has stopped. Press any key to close this window.
pause >nul
