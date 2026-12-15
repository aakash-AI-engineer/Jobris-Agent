Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = baseDir

pyw = baseDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
    WScript.Quit 1
End If

' Skip launch if port 8765 is already listening
Set oExec = shell.Exec("powershell -NoProfile -WindowStyle Hidden -Command ""if (Test-NetConnection 127.0.0.1 -Port 8765 -InformationLevel Quiet -WarningAction SilentlyContinue) { exit 0 } else { exit 1 }""")
Do While oExec.Status = 0
    WScript.Sleep 100
Loop
If oExec.ExitCode = 0 Then
    WScript.Quit 0
End If

' Remove stale lock files if no chrome.exe is active
Set psChrome = shell.Exec("powershell -NoProfile -WindowStyle Hidden -Command ""if (Get-Process chrome -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }""")
Do While psChrome.Status = 0
    WScript.Sleep 100
Loop
If psChrome.ExitCode <> 0 Then
    On Error Resume Next
    fso.DeleteFile baseDir & "\playwright_profile\Singleton*", True
    fso.DeleteFile baseDir & "\playwright_profile\lockfile", True
    On Error GoTo 0
End If

shell.Run """" & pyw & """ main.py --ui --no-browser --port 8765", 0, False
