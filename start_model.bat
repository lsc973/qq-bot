@echo off
setlocal
cd /d "%~dp0"

set "PORT=8080"
set "SERVER="
for /f "delims=" %%i in ('dir /b /s "tools\llamacpp\llama-server.exe" 2^>nul') do if not defined SERVER set "SERVER=%%i"

if not defined SERVER (
  echo.
  echo   [ERROR] llama-server.exe not found.
  echo   Run first:  python setup_local_model.py
  echo.
  pause
  exit /b 1
)

set "MODEL="
for /f "delims=" %%i in ('dir /b /s "tools\models\*.gguf" 2^>nul') do if not defined MODEL set "MODEL=%%i"

if not defined MODEL (
  echo.
  echo   [ERROR] No .gguf model found in tools\models\
  echo   Run first:  python setup_local_model.py
  echo.
  pause
  exit /b 1
)

echo   server : %SERVER%
echo   model  : %MODEL%
echo   address: http://127.0.0.1:%PORT%/v1
echo.
echo   Keep this window open while the bot is running. Ctrl+C to stop.
echo ------------------------------------------------------------------

"%SERVER%" -m "%MODEL%" --host 127.0.0.1 --port %PORT% -c 4096 -t %NUMBER_OF_PROCESSORS% --jinja
pause
