# AGENTS.md

OpenCode plugin plus Windows companion for voice-driven desktop control ("talk, it clicks").

## Layout

- `src/index.ts` — OpenCode v2 server plugin: registers the Windows-MCP server, the `desktop` agent and the
  confirmation hook. Default export `{ id, setup }`, no package import.
- `src/risk.ts` — pure rules deciding which Windows-MCP calls need confirmation. Keep it pure.
- `src/prompt.ts` — the desktop agent's system prompt. Short and literal; small local models must follow it.
- `test/` — `bun test`. Table tests, one observable behaviour per case.

## Rules

- Safety decisions happen in code (`risk.ts` + `ctx.permission.assert`), never only in the prompt.
- Never add telemetry. Windows-MCP's telemetry stays off by default.
- No secrets, personal names, emails or machine paths in code, tests or docs.
- Tests run offline: no real model, no real desktop. Verify on a real Windows machine before calling a
  feature done, and say what was and wasn't exercised.
- Pin exact versions for any dependency and say why it is needed.
