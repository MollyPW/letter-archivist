@echo off
setlocal EnableExtensions
title Letter Archivist
cd /d "%~dp0"

REM Which Python to use, in order of preference:
REM   1. the private environment, if setup managed to make one
REM   2. whatever setup recorded in python-command.txt
REM   3. the usual names, as a last resort
set "APPPY="
if exist ".venv\Scripts\python.exe" set "APPPY="%CD%\.venv\Scripts\python.exe""

if not defined APPPY if exist "python-command.txt" (
    set /p APPPY=<"python-command.txt"
)

if not defined APPPY (
    echo  This looks like the first time. Running setup...
    echo.
    call setup-windows.bat
    if exist ".venv\Scripts\python.exe" (
        set "APPPY="%CD%\.venv\Scripts\python.exe""
    ) else (
        if exist "python-command.txt" set /p APPPY=<"python-command.txt"
    )
)

if not defined APPPY (
    echo  Could not work out which Python to use.
    echo  Run setup-windows.bat, then diagnose.bat if it fails again.
    pause
    exit /b 1
)

echo.
echo  Starting Letter Archivist. Your browser will open in a moment.
echo  Leave this black window open while you work.
echo  Close it, or press Ctrl+C, when you are finished.
echo.

%APPPY% app.py

echo.
echo  Letter Archivist has stopped.
pause
