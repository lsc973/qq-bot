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

echo.
echo   Checking local model service ...
"%PYEXE%" "%~dp0ensure_ollama.py"
echo.

rem Process interlock: guard_a -^> bot -^> guard_b -^> guard_a
rem Pass --no-guard or --check to skip interlock.
set "GUARD=1"
for %%A in (%*) do (
  if "%%~A"=="--no-guard" set "GUARD=0"
  if "%%~A"=="--check" set "GUARD=0"
)
if "%GUARD%"=="1" (
  echo   Starting process interlock: guard_a -^> bot -^> guard_b -^> guard_a
  "%PYEXE%" "%~dp0watchdog.py" --start
) else (
  "%PYEXE%" "%~dp0bot.py" %*
)
pause
