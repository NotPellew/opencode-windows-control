# opencode-windows-control

Talk to your Windows desktop through [OpenCode](https://opencode.ai). A `desktop` agent
clicks, types and reads apps on screen through [Windows-MCP](https://github.com/CursorTouch/Windows-MCP),
with any model you use in OpenCode, and asks you before anything that is hard to take back.

**Status:** early and moving fast. Windows 10/11 first; Linux is planned.

## What it does

- Adds a `desktop` agent (press Tab in OpenCode to switch to it) with a prompt for
  screen work: look with `Snapshot`, act on listed elements, check the result, repeat.
- Starts Windows-MCP for you, with its anonymous telemetry turned off.
- Asks before risky actions, in English and German UIs: clicking buttons such as
  Send/Senden or Delete/Löschen, pressing Enter in mail and chat apps, `Ctrl+Enter`,
  `Alt+F4`, `Shift+Delete`, PowerShell, file writes and deletes, registry writes,
  ending processes and starting executables.
- Keeps other agents (build, plan) away from the desktop tools unless you opt in.

Windows-MCP shows when the AI has control (a glowing screen edge and an `AI` cursor) and
gives control back when you move the mouse or press `Ctrl+Alt+Shift+Backspace`.

## Install (Windows)

1. Install [uv](https://docs.astral.sh/uv/) and Windows-MCP:
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   uv tool install windows-mcp
   ```
2. Install [OpenCode](https://opencode.ai) and sign in to a model provider.
3. Add the plugin to `%USERPROFILE%\.config\opencode\opencode.jsonc`:
   ```jsonc
   { "plugins": ["github:NotPellew/opencode-windows-control"] }
   ```
4. Start OpenCode, switch to the `desktop` agent and ask, for example,
   "open Notepad and write a shopping list".

## Options

```jsonc
{
  "plugins": [{
    "package": "github:NotPellew/opencode-windows-control",
    "options": {
      "server": "windows",          // MCP server name; tools are windows_<Tool>
      "agent": "desktop",           // agent id
      "allAgents": false,           // let every agent use the desktop tools
      "command": ["windows-mcp", "serve"],
      "environment": { "WINDOWS_MCP_CONTROL_POLICY": "balanced" },
      "steps": 60,                  // most model steps per request
      // Drive another machine's Windows-MCP instead of starting one locally:
      // "url": "http://100.x.y.z:8765/mcp",
      // "headers": { "Authorization": "Bearer {env:WINDOWS_MCP_KEY}" }
    }
  }]
}
```

## Development

```sh
bun test
```

Safety rules live in `src/risk.ts` and are pure functions with table tests in `test/`.

Offline practice apps for the agent (a Jira-like tracker, a Teams-like chat, 2048 and tic-tac-toe) are in
[`fixtures/`](fixtures/README.md): `uv run python fixtures/serve.py`, then open `http://127.0.0.1:8770/`.

## License

MIT
