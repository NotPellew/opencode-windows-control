# Companion design (v1, Windows only)

Decided 2026-12-15. Source: design review by GPT-6.3 Astra, amended with the owner's requirements.
Facts marked (verified) were checked in source/docs by the reviewer; everything else is a plan or an estimate.

## Owner requirements (binding)

- **Toggle, not hold.** A hotkey or the pop-up turns listening on; then the person just speaks. No key held while speaking.
- **Pop-up at the top of the screen** (small, always on top, never steals focus) with a **mute button**: muted = the
  microphone is not used and nothing heard is acted on, so the person can talk to other people. Unmute to talk to it again.
- Works with **any OpenCode model** the person picked. Tonight's target: `opencode-go/deepseek-v4.1-flash`
  (models.dev lists text+image input, tool calls, reasoning; unverified in practice).
- Windows 10/11 only in v1. No admin rights. German and English speech.
- Stop at any time: Esc twice, saying "Stopp"/"Stop"/"Abbrechen", or the pop-up's Stop button.
  Windows-MCP's own takeover (moving the mouse, Ctrl+Alt+Shift+Backspace) stays on.

## Architecture

Standalone Python companion run with uv (its own pinned Python 3.12 environment, separate from Windows-MCP's 3.14),
plus the existing TypeScript OpenCode plugin, which keeps owning desktop tools and permission enforcement.

```text
companion/
  pyproject.toml + uv.lock
  app.py          lifecycle and configuration
  overlay.py      Win32 pop-up, tray, hotkeys
  audio.py        microphone, resampling, VAD
  speech.py       local and remote recognizers
  stop.py         independent stop recognizer
  opencode.py     HTTP, SSE, reconnect, permissions
  controller.py   utterances, runs, cancellation
```

Threads: Win32 message loop on the main thread; asyncio networking thread; one inference worker. Audio callbacks only
copy samples into a bounded buffer. Nothing may block the pop-up or the stop path.

### Pop-up

- Per-monitor DPI awareness V2 before creating windows; anchor top-centre of the monitor's work area; handle
  `WM_DPICHANGED` and display changes.
- `WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` (+ layered for rounded/alpha), shown with `SW_SHOWNOACTIVATE`,
  so its buttons (toggle, mute, stop, Allow/Deny) are clickable without taking focus from the app being driven.
- `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (Windows 10 2004+) so it stays out of screenshots.
- UI Automation still sees it: keep it out of Windows-MCP's element list (e.g. `WINDOWS_MCP_EXCLUDE_PROCESSES` with the
  companion's process name, or filter in the plugin) and verify.
- States: Off · Listening · Muted · Hearing · Transcribing · Working (current step) · Needs approval · Done/Failed.
  Microphone state and agent state are shown separately.

### Speech

- `sounddevice` shared-mode capture → mono 16 kHz → Silero VAD (ONNX Runtime), 512-sample (32 ms) frames (verified).
- Initial endpointing (estimates to tune): pre-roll 320 ms; start 3 of 5 frames > 0.60; end < 0.35 for 650 ms
  (up to 1100 ms after a hesitation); min voiced 200 ms; max utterance 30 s.
- faster-whisper, multilingual `small`, CPU INT8, beam 1, preloaded, 4–6 threads. Language Auto/Deutsch/English.
  Estimated 0.8–2.5 s for a 5 s utterance on the laptop. Pluggable remote OpenAI-compatible `/v1/audio/transcriptions`
  (opt-in only, never a silent fallback).
- Voice stop: a small independent recognizer (e.g. Vosk with a constrained stop vocabulary) running beside VAD; stop
  words never go to the model.
- No text-to-speech in v1.

### Talking to OpenCode (v2 HTTP + SSE; verified against docs/openapi and generated client)

| Purpose | Call |
|---|---|
| Health/version | `GET /api/info` |
| Agent present | `GET /api/agent/desktop` |
| MCP state | `GET /api/mcp` |
| Models / default | `GET /api/model`, `GET /api/model/default` |
| Events | `GET /api/event` (SSE; wait for `server.connected`; live only, no replay) |
| Session | `POST /api/session` `{title, location:{directory}, agent:"desktop", model:{providerID,id}}` → `data.id` |
| Prompt | `POST /api/session/{sid}/prompt` `{id:"msg_<unique>", text, delivery:"steer"|"queue"}` (idempotent by id) |
| Permissions | `GET /api/session/{sid}/permission`, `POST /api/session/{sid}/permission/{requestID}/reply` `{decision:"once"|"reject"}` |
| Abort | `POST /api/session/{sid}/interrupt?resume=false`; cancel inbox items `DELETE /api/session/{sid}/inbox/{inboxID}` |
| Reconcile | `GET /api/session/active`, `/api/session/{sid}/message`, `/inbox`, `/permission` |

Events to show: `session.execution.started|succeeded|failed|interrupted`, `session.tool.called|progress|success|failed`,
`session.text.delta|ended`, `permission.asked|replied`, `session.idle`. Filter by `event.data.sessionID`.

Start a dedicated `opencode serve` on loopback with a random process-local `OPENCODE_PASSWORD` (HTTP Basic, user
`opencode`), never logged; or reuse the managed service.

Permissions: show `action` + `resources` (the plugin's `desktop_confirm` summary). Allow once / Deny only; never
`always`, never spoken approval.

Follow-ups: "and in German" → `steer`; "after that open Excel" → `queue`; "no, wait" → interrupt, then resubmit.

## Critical risk: Windows-MCP desktop ownership (verified in its docs/source)

Ownership persists between calls until `ControlStatus(release=true)`, user takeover (mouse movement over threshold,
Ctrl+Alt+Shift+Backspace) or server stop; physical keyboard input can be swallowed while the AI owns the desktop.
So: release ownership deterministically after a run, on interrupt, and **before** showing Allow/Deny; prove that
Esc-twice (Raw Input with `RIDEV_INPUTSINK`), voice stop and the pop-up buttons work while the AI holds control.
First-control consent dialog: 10 s countdown, auto-grants.

## Minimum lovable version (cut everything else first)

One toggle; mute; local German/English recognition; the non-activating pop-up with live state, transcript, current
step and final answer; a real Notepad/Calculator task with a follow-up; Allow/Deny; a working emergency stop; a simple
per-user uv launch.

Go/no-go: say "Öffne den Editor und schreibe einen kurzen Gruß", then "Jetzt auf Englisch", then interrupt a longer
action and immediately regain mouse and keyboard. The pop-up never steals focus, the agent cannot approve its own
request, and the microphone really closes when toggled off or muted.
