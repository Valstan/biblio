' Запустить.vbs — тихий запуск лайт-версии МиниГена: БЕЗ окна консоли.
'
' Заказ владельца (07.12.2026): «миниген-лайт запускается в том числе со своим
' открытым окном терминала, надо чтобы окно терминала не появлялось».
'
' Почему VBS, а не просто pythonw:
'   * `pythonw.exe` не создаёт консоль вообще — но найти его надо уметь;
'   * WScript.Shell.Run(..., 0) запускает процесс СЗАВЕДОМО без окна
'     (window style 0 = hidden) — даже если исполняемый файл консольный.
'   ⇒ окно терминала не появляется ни при обычном запуске, ни при автозапуске.
'
' Окно самой лайт-версии (панель со состоянием и кнопками) ОСТАЁТСЯ — скрывать
' надо именно терминал.
Option Explicit

Dim shell, fso, here, gui, pyw, i, envPath, parts, base, candidate, regBase, regKey, subKey

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
gui = here & "\minigen_lite_gui.py"

If Not fso.FileExists(gui) Then
    WScript.Echo "minigen_lite_gui.py not found next to this script."
    WScript.Quit 1
End If

' ── ищем pythonw.exe: сначала рядом с python.exe из PATH, потом в реестре ──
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
    ' реестр: HKLM\SOFTWARE\Python\PythonCore\<версия>\InstallPath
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
    ' последний шанс: pythonw.exe из PATH (как вызов по имени)
    pyw = "pythonw.exe"
End If

' ── запуск: window style 0 = без окна ──
shell.Run Chr(34) & pyw & Chr(34) & " " & Chr(34) & gui & Chr(34), 0, False
