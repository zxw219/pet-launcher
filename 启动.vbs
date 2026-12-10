Option Explicit

Dim files, shell, root, pythonw, localAppData, desktopPythonw, appFile, result, reason
Dim home, basePythonw, processEnvironment
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

root = files.GetParentFolderName(WScript.ScriptFullName)
pythonw = files.BuildPath(root, ".venv\Scripts\pythonw.exe")
localAppData = shell.Environment("PROCESS")("LOCALAPPDATA")
If Len(localAppData) > 0 Then
    desktopPythonw = files.BuildPath(localAppData, "pet-launcher\venv\Scripts\pythonw.exe")
    If files.FileExists(desktopPythonw) Then pythonw = desktopPythonw
End If
appFile = files.BuildPath(root, "app.py")
If Not files.FileExists(pythonw) Then
    Fail "Missing .venv\Scripts\pythonw.exe. Set up the project virtual environment first."
End If
If Not files.FileExists(appFile) Then
    Fail "Missing app.py next to the launcher."
End If

' Use the installed interpreter directly and let CPython load the selected venv.
home = PythonHome(files.BuildPath(files.GetParentFolderName(files.GetParentFolderName(pythonw)), "pyvenv.cfg"))
If Len(home) = 0 Then Fail "Cannot read the Python home in pyvenv.cfg."
basePythonw = files.BuildPath(home, "pythonw.exe")
If Not files.FileExists(basePythonw) Then Fail "Cannot find the installed interpreter: " & basePythonw

On Error Resume Next
shell.CurrentDirectory = root
Set processEnvironment = shell.Environment("PROCESS")
processEnvironment("__PYVENV_LAUNCHER__") = pythonw
result = shell.Run("""" & basePythonw & """ -B """ & appFile & """", 1, False)
If Err.Number <> 0 Then
    reason = "Could not start pet-launcher (" & Hex(Err.Number) & ")."
    On Error GoTo 0
    Fail reason
End If
On Error GoTo 0

Function PythonHome(configPath)
    Dim stream, configText, line, separator
    PythonHome = ""
    If Not files.FileExists(configPath) Then Exit Function
    On Error Resume Next
    Set stream = CreateObject("ADODB.Stream")
    If Err.Number <> 0 Then Exit Function
    stream.Type = 2
    stream.Charset = "utf-8"
    stream.Open
    stream.LoadFromFile configPath
    configText = stream.ReadText
    stream.Close
    If Err.Number <> 0 Then Exit Function
    On Error GoTo 0
    For Each line In Split(Replace(configText, vbCrLf, vbLf), vbLf)
        separator = InStr(line, "=")
        If separator > 0 Then
            If LCase(Trim(Left(line, separator - 1))) = "home" Then
                PythonHome = Trim(Mid(line, separator + 1))
                Exit Function
            End If
        End If
    Next
End Function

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
