@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto deps
py -3.12 -m venv .venv || py -3 -m venv .venv || python -m venv .venv
if errorlevel 1 (
  echo Python 3.12 not found. Install it from https://www.python.org/downloads/ and run this file again.
  pause
  exit /b 1
)
:deps
.venv\Scripts\python -m pip install -e . || (echo Install failed. Check the network and run this file again. & pause & exit /b 1)
if not "%~1"=="" (
  .venv\Scripts\python -m app %*
  exit /b
)
call start.bat
