@echo off
rem minigen-lite - launcher for the light version of MiniGen.
rem ASCII only, no BOM - cmd reads it as-is.
rem Comments are ASCII on purpose: .cmd is read in the OEM codepage, and Cyrillic
rem here would show up as garbage in Notepad on another machine.
rem
rem Owner request (07.12.2026): the terminal window must NOT appear.
rem   * a .cmd ALWAYS creates a console window for itself, so this file is only
rem     a compatibility shim: it hands over to the VBS launcher (wscript,
rem     hidden) and exits at once - the terminal does not stay on screen;
rem   * the flash-free entries are the shortcut (pythonw.exe) and the VBS
rem     launcher. Use those in day-to-day work.
setlocal
cd /d "%~dp0"

rem The VBS launcher has an ASCII name on purpose: this .cmd is read in the OEM
rem codepage, so a Cyrillic path here would be mangled.
set "VBS=%~dp0launch.vbs"

if exist "%VBS%" (
    start "" wscript.exe //nologo "%VBS%" %*
    exit /b 0
)

rem No VBS launcher (very old install) - fall back to pythonw.exe directly,
rem so the terminal still does not stay on screen.
set "PYW="
for %%P in (pythonw.exe) do if not defined PYW if exist "%%~$PATH:P" set "PYW=%%~$PATH:P"
if not defined PYW (
    echo.
    echo  Python 3.9+ (pythonw.exe) not found in PATH.
    echo  Install Python, then run this file again.
    echo.
    pause
    exit /b 1
)

start "" "%PYW%" "%~dp0minigen_lite_gui.py" %*
exit /b 0
