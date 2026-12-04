' Open the XRAI Enhance window with pythonw so no console stays on screen.
Option Explicit

Dim fso, shell, repo, pythonw, ui, command
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

repo = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = repo & "\.venv\Scripts\pythonw.exe"
ui = repo & "\apps\xrai-ui.py"

If Not fso.FileExists(pythonw) Then
    MsgBox "XRAI Enhance is not installed yet." & vbCrLf & vbCrLf & _
        "Open PowerShell in this folder and run:" & vbCrLf & _
        "powershell -ExecutionPolicy Bypass -File .\install.ps1", _
        vbExclamation, "XRAI Enhance"
    WScript.Quit 1
End If

If Not fso.FileExists(ui) Then
    MsgBox "apps\xrai-ui.py is missing from:" & vbCrLf & repo, vbCritical, "XRAI Enhance"
    WScript.Quit 1
End If

shell.CurrentDirectory = repo
command = """" & pythonw & """ """ & ui & """"
shell.Run command, 0, False
