Option Explicit

Dim shell
Dim fileSystem
Dim scriptDirectory
Dim pythonScript
Dim pythonArguments
Dim command
Dim index

Set shell = CreateObject("WScript.Shell")
Set fileSystem = CreateObject("Scripting.FileSystemObject")

scriptDirectory = fileSystem.GetParentFolderName(WScript.ScriptFullName)
pythonScript = fileSystem.BuildPath(scriptDirectory, "mobilization_personal_scan.py")
pythonArguments = QuoteArgument(pythonScript)

For index = 0 To WScript.Arguments.Count - 1
    pythonArguments = pythonArguments & " " & QuoteArgument(WScript.Arguments(index))
Next

' Prefer the windowless Python launcher installed with standard Python for
' Windows. Fall back to pythonw.exe when pyw.exe is unavailable.
On Error Resume Next
command = "pyw.exe -3 " & pythonArguments
shell.Run command, 0, False

If Err.Number <> 0 Then
    Err.Clear
    command = "pythonw.exe " & pythonArguments
    shell.Run command, 0, False
End If
On Error GoTo 0

Function QuoteArgument(ByVal value)
    QuoteArgument = Chr(34) & Replace(CStr(value), Chr(34), Chr(34) & Chr(34)) & Chr(34)
End Function
