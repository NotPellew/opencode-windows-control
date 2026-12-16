# opencode-windows-control

Talk to your Windows desktop through [OpenCode](https://opencode.ai). A `desktop` agent
clicks, types and reads apps on screen through [Windows-MCP](https://github.com/CursorTouch/Windows-MCP),
with any model you use in OpenCode, and asks you before anything that is hard to take back.

**Status:** early and moving fast. Windows 10/11 first; Linux is planned.

## What it does

- Adds a `desktop` agent (press Tab in OpenCode to switch to it) that works only through
  the screen: it gets the `windows_*` tools and nothing else.
- Starts Windows-MCP for you, with its anonymous telemetry turned off, and waits for it
  on the first request so the model has its tools from the start.
- Adds `windows_Open`, which opens web pages (in Edge, InPrivate on request), Settings
  pages, folders and a few built-in apps directly and brings the window to the front,
  instead of waiting up to 10 seconds for Windows-MCP's `App`.
- Keeps the model's view short: a `Snapshot` shows the focused window's elements and the
  other windows' names, and every action's result ends with the screen after it.
- Asks before risky actions, in English and German UIs, and names the target: clicking
  Send/Senden or Delete/Löschen, Delete or Ctrl+D in File Explorer (with the selected
  files), Enter or Delete in mail and chat apps, `Ctrl+Enter`, `Alt+F4`, `Shift+Delete`,
  drag and drop, starting executables, and any Windows-MCP tool or mode it does not know.
  A send shows who gets the message and its text (first 80 characters), read from the
  screen: `Send a message. To: Max Müller. Text: "Bin gleich da". (...)`. What it cannot
  read it calls unknown (`To: recipient unknown`) instead of leaving it out.
- Pressing Space or Enter on a focused button, or typing at it, counts as clicking it.
  Enter in a web page's form field asks (it may submit the form). Shortcuts other than
  moving, selecting, copying, pasting and undo ask. Web addresses that act when loaded
  (unsubscribe, delete, approve ...) ask. Several risky clicks in one call are refused.
- Checks the call Windows-MCP will run: a label wins over a location, as in Windows-MCP.
  After you approve, it looks again and stops if the screen no longer matches what you
  approved. Once you decline a step, the agent can only look until your next message.
- Gives the desktop back to you before every confirmation and after every request,
  however it ends: Windows-MCP otherwise keeps control and swallows your keyboard.
- Keeps other agents (build, plan) away from the desktop tools unless you opt in.

Windows-MCP shows when the AI has control (a glowing screen edge and an `AI` cursor) and
gives control back when you move the mouse or press `Ctrl+Alt+Shift+Backspace`. Before it
takes the desktop again after you used it, it shows a consent prompt with a 10 second
countdown. For demos you can shorten that in `%USERPROFILE%\.windows-mcp\config.toml`:

```toml
[control]
consent_countdown_seconds = 1
```

Moving the mouse and `Ctrl+Alt+Shift+Backspace` still take control back at once.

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
      "compact": true,              // short Snapshots, screen after each action, windows_Open
      "codemode": false,            // offer the desktop tools through Code Mode instead (gated
                                    // the same, but slower: hero median 33.7 s vs 23.8 s direct)
      // Sites the agent searches by opening the results page directly ({query} = the words):
      "searches": { "Jira": "https://jira.example.org/issues/?jql=text~%22{query}%22" },
      "inprivate": false,           // true: every web page opens InPrivate (demos)
      // Drive another machine's Windows-MCP instead of starting one locally:
      // "url": "http://100.x.y.z:8765/mcp",
      // "headers": { "Authorization": "Bearer {env:WINDOWS_MCP_KEY}" }
    }
  }]
}
```

By default Windows-MCP starts without `Registry`, `Process`, `Notification`,
`DisplayInventory`, `MultiEdit`, `Scrape`, `PowerShell` and `FileSystem`, so the agent
finds files on screen and your first confirmation is about the real action. Set
`"environment": { "WINDOWS_MCP_EXCLUDE_TOOLS": "" }` to get them back. The agent is also
denied those tools by name, so this holds when Windows-MCP runs elsewhere (`url`).

`searches` is the fast path for "find the ticket about …": one `windows_Open` with the
site and the person's words opens the results, instead of opening the site and typing
into its search box. With `opencode-go/deepseek-v4.1-flash#low` (less reasoning per
step) the demo Jira ticket was open 9.6-16.8 s after the request (3 runs).

## Voice companion

A companion app can steer the desktop agent through
`%LOCALAPPDATA%\opencode-windows-control\state.json`, written atomically:

```json
{ "sessionID": "ses_...", "run": 3, "mode": "provisional", "updatedAt": 1765843200000 }
```

For that session's desktop calls: `stopped` refuses every call before it runs;
`provisional` (the person is still speaking) runs only looking, scrolling, opening,
navigation keys and typing into an address or search box without Enter, and refuses
everything else without asking; `final` asks as usual. After the person approves a call,
the plugin reads the file again and refuses the call if they said Stop or started a new
request meanwhile. Other sessions are not affected.

## Development

```sh
bun test
```

Safety rules live in `src/risk.ts` (desktop calls), `src/gate.ts` (companion state) and
`src/open.ts` (what `windows_Open` may open); all are pure functions with table tests in
`test/`.

### Eval on a real desktop

`eval/run.ts` runs real tasks (Notepad, Calculator, File Explorer, Edge, Settings, a
Jira-like and a Teams-like page, a Downloads delete of a dummy file, ...) through the
`desktop` agent, each in a fresh session on a private `opencode serve`, answers
confirmations by a per-task policy (never "always"), checks the result independently and
appends redacted results to `eval/results.jsonl`:

```sh
bun eval/run.ts --model opencode-go/deepseek-v4.1-flash --tasks jira-fixture,notepad-de
bun eval/summarize.ts --labels before,after
```

It operates the real desktop: run it on a test machine or while you are away.

Offline practice apps for the agent (a Jira-like tracker, a Teams-like chat, 2048 and tic-tac-toe) are in
[`fixtures/`](fixtures/README.md): `uv run python fixtures/serve.py`, then open `http://127.0.0.1:8770/`.

## License

MIT
