@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0install.ps1"
if errorlevel 1 (
  pause
  exit /b 1
)
echo Reload DSH once to load the plugin.
".venv\Scripts\python.exe" run.py open
if errorlevel 1 pause
