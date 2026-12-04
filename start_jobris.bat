@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   Jobris · Agent Ambo for Wellfound (v1.0)
echo ==================================================

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found at .venv\Scripts\python.exe
    pause
    exit /b 1
)

REM Check for stale Chromium profile lock if no chrome.exe is actively running
if exist "playwright_profile\lockfile" (
    tasklist /FI "IMAGENAME eq chrome.exe" 2>NUL | find /I "chrome.exe" >NUL
    if errorlevel 1 (
        echo [INFO] Removing stale playwright_profile\lockfile...
        del /f /q "playwright_profile\lockfile" >NUL 2>&1
    ) else (
        echo [WARN] chrome.exe is currently running. Close any Wellfound Chromium window before starting a run.
    )
)

if exist "playwright_profile\SingletonLock" (
    tasklist /FI "IMAGENAME eq chrome.exe" 2>NUL | find /I "chrome.exe" >NUL
    if errorlevel 1 (
        echo [INFO] Removing stale playwright_profile\SingletonLock...
        del /f /q "playwright_profile\SingletonLock" >NUL 2>&1
    )
)

echo [INFO] Starting Agent Ambo Web Dashboard at http://127.0.0.1:8765 ...
".venv\Scripts\python.exe" main.py --ui --port 8765

endlocal
