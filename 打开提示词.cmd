@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" run.py prompts
if errorlevel 1 pause
