Option Explicit

Dim files, shell, root, pythonw, appFile, result, reason
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

root = files.GetParentFolderName(WScript.ScriptFullName)
pythonw = files.BuildPath(root, ".venv\Scripts\pythonw.exe")
appFile = files.BuildPath(root, "app.py")
If Not files.FileExists(pythonw) Then
    Fail "Missing .venv\Scripts\pythonw.exe. Set up the project virtual environment first."
End If
If Not files.FileExists(appFile) Then
    Fail "Missing app.py next to the launcher."
End If

On Error Resume Next
shell.CurrentDirectory = root
result = shell.Run("""" & pythonw & """ """ & appFile & """", 0, False)
If Err.Number <> 0 Then
    reason = "Could not start pet-launcher (" & Hex(Err.Number) & ")."
    On Error GoTo 0
    Fail reason
End If
On Error GoTo 0

Sub Fail(message)
    Dim folder, logfile, output
    On Error Resume Next
    folder = files.BuildPath(root, "data")
    If Not files.FolderExists(folder) Then files.CreateFolder folder
    If files.FolderExists(folder) Then
        If (files.GetFolder(folder).Attributes And 1024) = 0 Then
            logfile = files.BuildPath(folder, "pet-launcher.log")
            If files.FileExists(logfile) Then
                If (files.GetFile(logfile).Attributes And 1024) = 0 Then
                    If files.GetFile(logfile).Size < 524288 Then Set output = files.OpenTextFile(logfile, 8, False)
                End If
            Else
                Set output = files.OpenTextFile(logfile, 8, True)
            End If
            If IsObject(output) Then
                output.WriteLine Now & " ERROR bootstrap " & message
                output.Close
            End If
        End If
    End If
    MsgBox message, 16, "pet-launcher"
    WScript.Quit 1
End Sub
