' Hidden-window launcher: double-click this file to start the exe in this
' folder without showing any console/terminal window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set ws  = CreateObject("Wscript.Shell")
base = fso.GetParentFolderName(WScript.ScriptFullName)

' Find the first .exe in the same folder (the tool itself).
Set folder = fso.GetFolder(base)
Set exeFile = Nothing
For Each f In folder.Files
    If LCase(fso.GetExtensionName(f.Name)) = "exe" Then
        Set exeFile = f
        Exit For
    End If
Next

If exeFile Is Nothing Then
    MsgBox "No .exe found in this folder.", vbExclamation, "Launch failed"
    WScript.Quit 1
End If

' Arg 2 = 0 hides the window; Arg 3 = False does not wait.
ws.Run """" & exeFile.Path & """", 0, False
