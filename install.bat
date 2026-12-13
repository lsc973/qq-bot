@echo off
setlocal
cd /d "%~dp0"

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

call "%~dp0_findpython.bat"

if not defined PYEXE (
  echo.
  echo   [ERROR] No usable Python ^(3.9 or newer^) found.
  echo   Please install it from https://www.python.org/downloads/
  echo   Remember to check "Add python.exe to PATH" during setup.
  echo.
  pause
  exit /b 1
)

"%PYEXE%" "%~dp0install.py"
set "RC=%errorlevel%"
if not "%RC%"=="0" pause
exit /b %RC%
