@echo off
rem minigen-lite - light version of MiniGen (keeps the default desktop logged in).
rem ASCII only, no BOM - cmd reads it as-is.
rem Comments are ASCII on purpose: .cmd is read in the OEM codepage, and Cyrillic
rem here would show up as garbage in Notepad on another machine.
setlocal
cd /d "%~dp0"

set "PY="
for %%P in (python.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=%%~$PATH:P"
if not defined PY for %%P in (py.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=%%~$PATH:P"

if not defined PY (
    echo.
    echo  Python 3.9+ not found in PATH.
    echo  Install Python, then run this file again.
    echo.
    pause
    exit /b 1
)

start "" "%PY%" "%~dp0minigen_lite_gui.py" %*
if errorlevel 1 (
    echo.
    echo  Failed to start the light version window.
    pause
    exit /b 1
)
