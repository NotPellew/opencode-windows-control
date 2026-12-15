@echo off
rem Starts the voice companion. Double-click it, or run it with the companion's options:
rem   start.cmd --help
setlocal
set "OWC_LOG=%LOCALAPPDATA%\owc-voice\logs\owc-voice.log"

where uv >nul 2>nul
if errorlevel 1 (
  echo uv was not found on PATH. Install it from https://docs.astral.sh/uv/ and run this again.
  echo.
  pause
  exit /b 1
)

echo Starting the voice companion. Log file: %OWC_LOG%
uv run --project "%~dp0." owc-voice %*
set "OWC_EXIT=%ERRORLEVEL%"

if not "%OWC_EXIT%"=="0" (
  echo.
  echo The voice companion stopped with exit code %OWC_EXIT%.
  echo Details are in the log file: %OWC_LOG%
  echo.
  pause
)
exit /b %OWC_EXIT%
