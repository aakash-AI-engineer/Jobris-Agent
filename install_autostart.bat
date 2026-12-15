@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "TARGET=%ROOT%\start_jobris_bg.vbs"
set "SHORTCUT=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\JobrisAgent.lnk"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%SHORTCUT%'); $s.TargetPath = '%TARGET%'; $s.WorkingDirectory = '%ROOT%'; $s.Description = 'Jobris Background Engine (port 8765)'; $s.Save()"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='wscript.exe \"%TARGET%\"'; CurrentDirectory='%ROOT%'} | Out-Null"
echo [OK] Installed Windows Startup shortcut: %SHORTCUT%
echo [DONE] Jobris engine runs independently on http://127.0.0.1:8765 - no Antigravity needed.
endlocal
