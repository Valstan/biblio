' launch.vbs - silent start of the MiniGen light version: NO console window.
'
' Owner request (07.12.2026): the terminal window must not appear.
'
' Why a VBS and not just pythonw:
'   * pythonw.exe creates no console at all - but it has to be found;
'   * WScript.Shell.Run(..., 0) starts a process with NO window (window style
'     0 = hidden) even when the executable is a console one.
'   => no terminal window on a normal start and on an autostart either.
'
' The light-version window itself (state panel and buttons) STAYS - only the
' terminal has to be hidden.
'
' The file name is ASCII on purpose: a .cmd file is read in the OEM codepage,
' so a Cyrillic name here would be mangled when the .cmd shim calls it.
Option Explicit

Dim shell, fso, here, gui, pyw, i, envPath, parts, base, candidate, regBase, subKey

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
gui = here & "\minigen_lite_gui.py"

If Not fso.FileExists(gui) Then
    WScript.Echo "minigen_lite_gui.py not found next to this script."
    WScript.Quit 1
End If

' -- find pythonw.exe: next to a python.exe from PATH, then in the registry --
pyw = ""

envPath = shell.ExpandEnvironmentStrings("%PATH%")
parts = Split(envPath, ";")
For i = 0 To UBound(parts)
    base = Trim(parts(i))
    If base <> "" Then
        candidate = fso.BuildPath(base, "pythonw.exe")
        If fso.FileExists(candidate) Then
            pyw = candidate
            Exit For
        End If
    End If
Next

If pyw = "" Then
    ' registry: HKLM\SOFTWARE\Python\PythonCore\<version>\InstallPath
    On Error Resume Next
    regBase = "HKLM\SOFTWARE\Python\PythonCore"
    For Each subKey In shell.RegRead(regBase & "\CurrentVersion\InstallPath")
        If subKey <> "" Then
            candidate = fso.BuildPath(subKey, "pythonw.exe")
            If fso.FileExists(candidate) Then
                pyw = candidate
                Exit For
            End If
        End If
    Next
    On Error Goto 0
End If

If pyw = "" Then
    ' last resort: pythonw.exe resolved by PATH at run time
    pyw = "pythonw.exe"
End If

' -- start: window style 0 = no window --
shell.Run Chr(34) & pyw & Chr(34) & " " & Chr(34) & gui & Chr(34), 0, False
