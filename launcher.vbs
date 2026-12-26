Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
currentDir = fso.GetParentFolderName(WScript.ScriptFullName)
WshShell.CurrentDirectory = currentDir
venvPyw = currentDir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(venvPyw) Then
    WshShell.Run """" & venvPyw & """ """ & currentDir & "\launcher_service.py""", 0, False
Else
    WshShell.Run "pythonw """ & currentDir & "\launcher_service.py""", 0, False
End If