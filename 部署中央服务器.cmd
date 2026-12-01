@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo Python environment is missing: %PYTHON%
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%ROOT%deploy\windows\install-central-server.ps1" -RepositoryRoot "%ROOT%" -Python "%PYTHON%"
if errorlevel 1 (
  echo.
  echo Central server setup is not complete. Read the message above.
  pause
  exit /b 1
)
echo.
echo Jingcang central server is ready.
pause
