@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto deps
where py >nul 2>&1
if errorlevel 1 (
  python -m venv .venv
) else (
  py -3 -m venv .venv
)
if errorlevel 1 goto fail
:deps
if exist ".venv\ready-v403" goto run
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
if not exist "chromium\chrome.exe" if not exist "chromium\chrome-headless-shell.exe" (
  ".venv\Scripts\python.exe" -m playwright install chromium
  if errorlevel 1 goto fail
)
echo installed >".venv\ready-v403"
:run
".venv\Scripts\python.exe" launcher.py
if errorlevel 1 goto fail
exit /b 0
:fail
echo Startup failed. Check Python 3.12, network and port 8000.
pause
exit /b 1
