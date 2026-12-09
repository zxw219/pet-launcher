Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

root = files.GetParentFolderName(WScript.ScriptFullName)
pythonw = files.BuildPath(root, ".venv\Scripts\pythonw.exe")
If Not files.FileExists(pythonw) Then
    MsgBox "Missing .venv\Scripts\pythonw.exe. Set up the project virtual environment first.", 16, "pet-launcher"
    WScript.Quit 1
End If

shell.CurrentDirectory = root
shell.Run """" & pythonw & """ """ & files.BuildPath(root, "app.py") & """", 0, False
