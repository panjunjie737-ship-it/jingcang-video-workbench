@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHON=%ROOT%.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
  echo Python environment is missing: %PYTHON%
  echo Complete the local installation before enabling automatic updates.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%ROOT%deploy\windows\install-auto-update.ps1" -RepositoryRoot "%ROOT%" -Python "%PYTHON%"
if errorlevel 1 (
  echo Automatic update installation failed.
  pause
  exit /b 1
)
echo Automatic updates are enabled.
pause
