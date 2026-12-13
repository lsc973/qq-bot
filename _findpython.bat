@echo off
rem ============================================================
rem  Find a usable Python (3.9 or newer).
rem  Result is written to the environment variable PYEXE.
rem  Called by start.bat / check.bat / install.bat.
rem ============================================================
set "PYEXE="

call :try "%~dp0.venv\Scripts\python.exe"
for /f "delims=" %%i in ('where python 2^>nul') do call :try "%%i"
for /f "delims=" %%i in ('where python3 2^>nul') do call :try "%%i"
for /d %%d in ("%LOCALAPPDATA%\Programs\Python\Python3*") do call :try "%%d\python.exe"
for /d %%d in ("C:\Program Files\Python3*") do call :try "%%d\python.exe"
for /d %%d in ("C:\Python3*") do call :try "%%d\python.exe"
call :try "%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"

exit /b 0

:try
if defined PYEXE exit /b 0
if not exist "%~1" exit /b 0
"%~1" -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
if not errorlevel 1 set "PYEXE=%~1"
exit /b 0
