@echo off
rem Double-click to start BTC Books. Needs Python 3.11+ from https://www.python.org/downloads/
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 run.py %*
) else (
  python run.py %*
)
if errorlevel 1 pause
