@echo off
rem Morning demo in one step: starts the local demo fixtures (Jira, chat, games) unless they
rem already run, then the voice companion with the Jira search pointed at them.
rem Extra options go to the companion, e.g.:  demo.cmd --model opencode-go/deepseek-v4.1-flash
setlocal
set "OWC_ROOT=%~dp0.."
powershell.exe -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 http://127.0.0.1:8770/api/state | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  echo Starting the demo fixtures on http://127.0.0.1:8770/ in a minimized window.
  start "owc demo fixtures" /min /d "%OWC_ROOT%" uv run --no-project python fixtures\serve.py
) else (
  echo The demo fixtures already run on http://127.0.0.1:8770/
)
call "%~dp0start.cmd" --jira-search-url "http://127.0.0.1:8770/jira/?q={query}" ^
  --web-app "chat=http://127.0.0.1:8770/chat/" --web-app "teams=http://127.0.0.1:8770/chat/" ^
  --web-app "2048=http://127.0.0.1:8770/game/2048/" --web-app "tic-tac-toe=http://127.0.0.1:8770/game/tictactoe/" %*
exit /b %ERRORLEVEL%
