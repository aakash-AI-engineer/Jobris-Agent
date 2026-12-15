@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SHORTCUT=%STARTUP_DIR%\JobrisAgent.lnk"
set "TARGET=%ROOT%\start_jobris_bg.vbs"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%SHORTCUT%'); $s.TargetPath = '%TARGET%'; $s.WorkingDirectory = '%ROOT%'; $s.Description = 'Jobris Background Auto-Apply Engine (port 8765)'; $s.Save()"

echo [OK] Installed Windows Startup shortcut: %SHORTCUT%
echo [OK] Launching Jobris background engine now...
wscript.exe "%TARGET%"
echo [DONE] Open your Netlify URL or http://127.0.0.1:8765 anytime - no Antigravity needed.
endlocal
