@echo off
setlocal EnableExtensions
title Letter Archivist - Setup
cd /d "%~dp0"

REM This file has one job: find a Python that runs. Everything else is
REM decided by tools\setup.py, which can say much more when it goes wrong.

set "PYEXE="
call :try py -3
call :try python
call :try python3
call :try "%LocalAppData%\Programs\Python\Python313\python.exe"
call :try "%LocalAppData%\Programs\Python\Python312\python.exe"
call :try "%LocalAppData%\Programs\Python\Python311\python.exe"
call :try "%ProgramFiles%\Python313\python.exe"
call :try "%ProgramFiles%\Python312\python.exe"
call :try "%ProgramFiles%\Python311\python.exe"

if not defined PYEXE goto :no_python

%PYEXE% "tools\setup.py"
set "RESULT=%ERRORLEVEL%"

echo.
if not "%RESULT%"=="0" (
    echo  Setup did not finish. If you want help, double-click
    echo  diagnose.bat and send the report it writes.
    echo.
)
pause
exit /b %RESULT%

:try
REM Ask a candidate to run one line of Python. A real interpreter answers;
REM a missing file and the Microsoft Store placeholder do not.
if defined PYEXE goto :eof
%* -c "import sys" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%*"
goto :eof

:no_python
echo.
echo  ============================================================
echo    Letter Archivist - setup
echo  ============================================================
echo.
echo  Python was not found on this computer.
echo.
echo  Install it from https://www.python.org/downloads/windows/
echo.
echo  IMPORTANT: on the FIRST screen of the installer, tick
echo    "Add python.exe to PATH"
echo  before clicking Install. Missing that box is the single most
echo  common reason this step fails.
echo.
echo  If Windows opens the Microsoft Store when you type "python",
echo  that is a placeholder rather than a real installation --
echo  install from python.org as above and it will be used instead.
echo.
pause
exit /b 1
