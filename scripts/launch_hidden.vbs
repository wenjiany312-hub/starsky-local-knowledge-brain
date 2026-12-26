' Starsky Local Knowledge Brain - Hidden Console Launcher for Windows
Option Explicit
Dim fso, shell, scriptDir, rootDir, pywExe, pyExe, targetPy, launcherPy, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
rootDir = fso.GetParentFolderName(scriptDir)
pywExe = fso.BuildPath(rootDir, ".venv\Scripts\pythonw.exe")
pyExe = fso.BuildPath(rootDir, ".venv\Scripts\python.exe")
launcherPy = fso.BuildPath(rootDir, "launcher_service.py")

If fso.FileExists(pywExe) Then
    targetPy = pywExe
ElseIf fso.FileExists(pyExe) Then
    targetPy = pyExe
Else
    MsgBox "Virtual environment not found. Please run install-windows.cmd first.", 16, "Starsky Knowledge Brain"
    WScript.Quit 1
End If

shell.CurrentDirectory = rootDir
cmd = """" & targetPy & """ """ & launcherPy & """"
' 0 = vbHide: guarantees zero black console window even when falling back to python.exe
shell.Run cmd, 0, False
