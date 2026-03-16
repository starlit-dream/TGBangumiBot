@echo off
setlocal
cd /d %~dp0

echo Ensuring config.local.json is present and valid...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" -SkipDocker -NoInstall -OnlyConfig
if errorlevel 1 (
  echo Setup/config failed.
  exit /b 1
)

if not exist .venv\Scripts\python.exe (
  echo Creating venv...
  python -m venv .venv
)

echo Installing dependencies...
.\.venv\Scripts\python -m pip install -r requirements.txt

echo Starting bot...
.\.venv\Scripts\python main.py

echo.
pause
