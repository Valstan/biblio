Set sh = CreateObject("WScript.Shell")
sh.Run "wscript.exe ""C:\Users\valstan\bin\minigen_dsh_watch_tray.vbs""", 0, False
sh.Run "C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""C:\Users\valstan\bin\minigen_dsh_watch_tray.ps1"" -Status", 0, True
