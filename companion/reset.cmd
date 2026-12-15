@echo off
rem Resets the voice companion: stops it, and clears its run state and scratch notes.
rem Use "reset.cmd -DryRun" to only list what would be done.
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\reset.ps1" %*
set "OWC_EXIT=%ERRORLEVEL%"
rem Keep the window open when started by double-click (the command line then names this file), not from a terminal.
set "OWC_CMDLINE=%cmdcmdline:"=%"
call set "OWC_AFTER=%%OWC_CMDLINE:%~f0=%%"
if not "%OWC_AFTER%"=="%OWC_CMDLINE%" pause
exit /b %OWC_EXIT%
