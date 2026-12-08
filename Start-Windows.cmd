@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Windows.ps1"
if errorlevel 1 (
  echo.
  echo Launch failed. Check the error above.
)
pause
