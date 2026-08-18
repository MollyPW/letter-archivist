@echo off
setlocal EnableExtensions
title Letter Archivist - Diagnose
cd /d "%~dp0"

REM Prefer the Python the app is actually set up to use, so the report
REM describes the situation the app is really in.
set "PYEXE="
if exist ".venv\Scripts\python.exe" set "PYEXE="%CD%\.venv\Scripts\python.exe""
if not defined PYEXE call :try py -3
if not defined PYEXE call :try python
if not defined PYEXE call :try python3

if not defined PYEXE (
    echo.
    echo  No working Python was found at all.
    echo.
    echo  That is itself the answer: install Python from
    echo    https://www.python.org/downloads/windows/
    echo  and tick "Add python.exe to PATH" on the first screen.
    echo.
    pause
    exit /b 1
)

%PYEXE% "tools\diagnose.py"
echo.
echo  Open diagnostic-report.txt in this folder and send it on.
echo.
pause
exit /b 0

:try
if defined PYEXE goto :eof
%* -c "import sys" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof
