@echo off
cd /d "%~dp0"
echo Starting Quant Lab Workbench (Hot-Reload Enabled) at http://127.0.0.1:8001 ...
start "" http://127.0.0.1:8001
".venv\Scripts\python.exe" app.py
pause
