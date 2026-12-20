Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
appPath = fso.BuildPath(scriptDir, "app.py")

pywExe = "C:\Program Files\Python312\pythonw.exe"
If fso.FileExists(pywExe) Then
    cmd = """" & pywExe & """ """ & appPath & """"
Else
    cmd = "pyw -3 """ & appPath & """"
End If

shell.CurrentDirectory = scriptDir
shell.Run cmd, 0, False
