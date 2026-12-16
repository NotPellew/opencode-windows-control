# owc-voice: talk to your Windows desktop

A small companion for the `desktop` agent: you turn listening on and speak. The desktop agent
starts acting while you are still talking, and you can stop it at any time.

Windows 10 (2004+) and 11. No admin rights. German and English speech, recognized on this PC.

## Start

Needs [uv](https://docs.astral.sh/uv/), [OpenCode](https://opencode.ai) (signed in to a model
provider) and Windows-MCP (`uv tool install windows-mcp`), as in the main README.

```powershell
uv run --project companion owc-voice
```

Or double-click `companion\start.cmd`. The first start downloads the speech models into
`%LOCALAPPDATA%\owc-voice\models` (Vosk German and English, about 90 MB) and the faster-whisper
`small` model (about 480 MB, into the Hugging Face cache). After that, the companion starts in about
20 seconds, most of it Windows-MCP.

Log: `%LOCALAPPDATA%\owc-voice\logs\owc-voice.log`.

## Morning demo

**Start, one step:** double-click `companion\demo.cmd`. It starts the local demo fixtures (Jira,
chat, games on `http://127.0.0.1:8770/`) unless they already run, then the companion with the Jira
search pointed at them and "open the chat / Teams / 2048 / Tic-Tac-Toe" mapped to the fixture pages.
Web pages open in Edge InPrivate (`inprivate = true`, the default), so nothing lands in your normal
Edge window. Extra options go to the companion, e.g. `demo.cmd --model …`. Your own web apps go
in `config.toml` as `web_apps = { chat = "https://…" }`.

**Reset, one step:** double-click `companion\reset.cmd`. It stops the companion, clears its run state
and scratch notes, and resets the fixtures (chats, games, log). Run it between demo runs.

**Stopping while the agent acts.** From the agent's first desktop action until it is done,
Windows-MCP holds mouse and keyboard and swallows your physical input, clicks included; the cursor
does not move. So during an action, stop it by:

- saying **"Stopp"** (or "Stop", "Abbrechen"),
- **moving the mouse firmly** (a few centimetres) or pressing **Ctrl+Alt+Shift+Backspace**: Windows-MCP
  hands you the desktop and the companion stops the run,
- pressing **Esc twice**.

The pop-up says this while the agent acts. The **Stop** button works whenever the agent does not hold
the desktop (before its first action, while it waits for you, after you moved the mouse).

**Say**, with listening on:

| Say | What happens |
| --- | --- |
| "Öffne Edge und such das Jira-Ticket über die Druckerwarteschlange." | Edge opens while you speak, then the search; the agent opens DEMO-105. |
| "Open Edge and find the Jira ticket about the backup job." | The same in English; DEMO-115. |
| "Öffne den Editor und schreibe einen kurzen Gruß." then "Jetzt auf Englisch." | A new, empty Notepad note gets a greeting, then the English version. |
| "Navigate to my Downloads folder." then "Delete the T3 token." | Explorer opens at once; the agent selects the file and the delete waits for your **Allow once**, which names the one file and says it goes to the Recycle Bin. Use a dummy `T3-token.txt`. |
| "Öffne Teams und schreib Anna Becker, dass ich zehn Minuten später komme. Aber noch nicht abschicken." | The chat opens while you speak; the agent finds Anna Becker (not Anna Berger) and types the draft without sending it. |
| "Öffne den Chat und schick mir selbst die Nachricht: Test vom Sprachassistenten." | One confirmation naming "Alex (Du)" and the text; after **Allow once** it is sent to your self-chat. |
| "Öffne Tic-Tac-Toe und spiel eine Runde gegen den Computer." | The game opens while you speak; the agent plays one round (the computer plays well: expect a draw). |
| "Öffne den Rechner und rechne nacheinander eins plus eins, zwei plus zwei … bis zwanzig plus zwanzig." then "Stopp" | A long task, stopped at once; mouse and keyboard are yours again. |

**Results** (WAV input through the real app, local fixtures, `opencode-go/deepseek-v4.1-flash#low`,
streaming recognizer on a home GPU, web pages InPrivate; plugin at main 751302a, one run each, all
on the same morning):

| Flow | Result | Time from the start of the sentence |
| --- | --- | --- |
| Stop during a long Calculator task: button, "Stopp", Esc twice (synthetic) | pass: run interrupted 15–16 ms after Stop, desktop back within 15–172 ms, no action in the next 10 s | — |
| Stop button clicked 0.17–0.47 s into an agent click or typing | pass, 3 of 3 (at main faf2d27; not rerun) | — |
| Jira, German (DEMO-105) | pass: ticket open 6.7 s after you stop speaking (median of 3 at main 0578caa: 6.0 s) | 14 s |
| Jira, English (DEMO-115) | pass: ticket open 6.0 s after you stop speaking (median of 3 at main 0578caa: 6.3 s) | 12 s |
| Notepad greeting, then "Jetzt auf Englisch" | pass, no confirmation | 16 s, then 28 s |
| Downloads, then "Delete the T3 token" | pass: one confirmation naming only `T3-token.txt`, Recycle Bin | 5 s, then 24 s |
| Teams-like draft to Anna Becker | pass: right person, draft typed, nothing sent, no confirmation | 20 s |
| Self-chat send to "Alex (Du)" | pass: exactly one confirmation naming the chat and the text, then sent | 22 s |
| Chat send to Anna Becker, denied, then Stop | pass: the confirmation named her and the text; nothing sent | — |
| Tic-tac-toe | pass: one round, a draw, no confirmation | 38 s |
| Pop-up kept out of Windows-MCP's view; its clicks keep focus | pass | — |
| Moving the mouse during an action stops the run | tested in code only | — |

**Confirmations you will see** (and only these): deleting the token, `Press delete in "Downloads –
Datei-Explorer" (moves to the Recycle Bin: "T3-token.txt")`; sending to yourself, `Send a message.
To: Alex (Du). Text: "…" (what the field already holds is unknown). (…)`; and the same for a message
to anyone else. Jira, Notepad, the draft and the game ask nothing.

**If the pop-up says "Mikrofon liefert Stille – Datenschutz/Stummschaltung prüfen"**, the open
microphone has delivered (near) digital silence for 2 s. Check, in this order:

1. The keyboard's microphone-mute key (often with an LED) or a mute switch on the device.
2. *Einstellungen › System › Sound › Eingabe*: the right microphone is selected, and its level bar
   moves when you speak (*Mikrofon testen*).
3. *Einstellungen › Datenschutz und Sicherheit › Mikrofon*: *Mikrofonzugriff*, *Apps den Zugriff auf
   Ihr Mikrofon erlauben* and *Desktop-Apps den Zugriff auf Ihr Mikrofon erlauben* are on.
4. The laptop maker's audio or privacy tool, or a BIOS setting that disables the microphone.

Not tested yet, please check once by hand: a live microphone (on the test laptop it delivered
silence), a physical mouse move and Ctrl+Alt+Shift+Backspace during an action (Windows-MCP ignores
injected input for its takeover), a physical Esc twice during an action, and a physical click on
Allow.

## Use

- **Ctrl+Alt+Space** turns listening on and off. While it is on, just speak; there is no key to
  hold.
- The pop-up at the top of the screen shows what it heard (grey while you are still speaking), what
  the agent is doing, and its answer. Clicking the pop-up never takes focus from the app being
  driven.
- **Mute** closes the microphone, so you can talk to people. Nothing heard while muted is acted
  on. **Off** does the same and also shows the companion as off.
- **Stop**, saying **"Stopp" / "Stop" / "Abbrechen"**, or pressing **Esc twice** stops the agent at
  once. It does not wait for the model. The companion interrupts the run, rejects anything waiting
  for approval, drops queued requests and gives the mouse and keyboard back. After a stop, nothing
  happens until you ask for something new.
- **Taking the mouse back is a Stop too.** While the agent works, Windows-MCP holds mouse and keyboard
  and swallows your input, a click included. Move the mouse firmly (a few centimetres) or press
  **Ctrl+Alt+Shift+Backspace**: Windows-MCP gives you the desktop, and the companion stops the run.
- When the agent wants to do something hard to undo (delete, send, …), the pop-up shows exactly what
  and waits for **Allow once** or **Deny**. Only a real click counts. Spoken "yes" does not, and the
  agent's own (synthetic) clicks on Allow are ignored. A click answers only the request it was
  shown for. Approval appears once you have finished speaking and the agent has let go of the mouse
  and keyboard.
- Synthetic clicks may mute or turn the microphone off, never unmute or turn it on.
- Follow-ups while it works: "Jetzt auf Englisch" adjusts the running task; "Danach …" / "After
  that …" queues; "Nein, warte …" / "No, wait …" interrupts and sends the rest.

Simple, reversible openers run without the model, as soon as the words are clear: "Öffne Edge",
"Öffne den Editor" (a new, empty tab), "Öffne den Rechner", "Navigate to my Downloads folder", and
"such das Jira-Ticket über …" when a Jira search URL is set: the search opens once the topic is clear
(again at the end if the topic grew). Once the results have loaded (at most 3 s), the request goes
to the model with the focused window's elements, fenced and labelled as screen data, so it clicks
the ticket without looking first. Everything else goes to the model.

## Settings

`%APPDATA%\owc-voice\config.toml`, all optional:

```toml
model = "opencode-go/deepseek-v4.1-flash#low"  # the default; provider/model#variant, "" = OpenCode's default
inprivate = true                   # web pages (the agent's and the companion's) open in Edge InPrivate
language = "auto"                  # auto | de | en
hotkey = "ctrl+alt+space"
start_listening = true
whisper_model = "small"            # used only when the streaming recognizer is unsure
use_whisper = true
fast_final_confidence = 0.90       # streaming result is used as final at or above this confidence
early_start = true                 # start reversible first steps before you finish speaking
input_device = ""                  # microphone name or index; empty = Windows default
windows_mcp_consent_seconds = 1    # countdown before the AI takes the desktop after you used it
windows_mcp_idle_seconds = 10.0    # Windows-MCP default; takeover by mouse or Ctrl+Alt+Shift+Backspace is unaffected
jira_search_url = "http://127.0.0.1:8770/jira/?q={query}"  # the demo fixture (a real Jira search works too); also the agent's "Jira" site search
browser_args = []                  # extra Edge arguments for the pages the companion opens itself
remote_stream_url = ""             # opt-in: streaming ASR websocket, e.g. "ws://<host>:<port>/"; audio leaves the PC
remote_phrases = ["Edge", "Jira", "Editor", "Notepad", "Downloads", "Stopp"]  # words to favour remotely
remote_stt_url = ""                # opt-in: OpenAI-compatible transcription; audio leaves the PC

# Only for this workspace's OpenCode server (never the global config), e.g. a provider relay:
# [opencode_config.providers.opencode-go.settings]
# baseURL = "http://127.0.0.1:4098/v1"
```

Command-line options override the file; see `owc-voice --help`.

## How it works

- The companion starts its **own Windows-MCP** (loopback HTTP, random key) and its **own
  `opencode serve`** (loopback, random password, never logged). It loads the desktop plugin
  through a generated file in `%LOCALAPPDATA%\owc-voice\workspace\.opencode\plugins`, so your
  OpenCode config is not changed. Owning Windows-MCP lets the companion hand the desktop back
  itself (`ControlStatus(release=true)`) on Stop and before every approval, without asking the
  model. If Windows-MCP does not answer, it is restarted, and its input hooks go with it. Both
  servers end when the companion ends, even after a crash (Windows job object).
- With `remote_stream_url` set, a remote streaming recognizer gives the text (a home server measured
  1.6 % WER and ~50 ms to the final text on the test phrases, against 7.9 % for local Vosk); Vosk keeps
  running beside it for the stop words and takes over if the server is unreachable, or for one
  request if its final text is more than 0.4 s late (an unfinished interim never counts).
- Speech: microphone → Silero VAD (end of utterance) → Vosk streaming recognizers for German and
  English (live partials and stop words; the more confident language wins) → final text. When Vosk
  is unsure, faster-whisper decides.
- It writes `%LOCALAPPDATA%\opencode-windows-control\state.json`
  (`provisional` / `final` / `stopped`). The plugin reads this file before every desktop call:
  stopped refuses everything, provisional refuses risky calls.
- The pop-up is excluded from screenshots and from Windows-MCP's element list
  (`WINDOWS_MCP_EXCLUDE_PROCESSES`). It has no child controls for the agent to find.

## Tests

```powershell
uv run --project companion pytest -q            # offline: no model, desktop, mic or network
```

Live tests drive the real app with WAV files instead of a voice (`--wav-input`), so nothing is
played through the speakers:

```powershell
uv run --project companion owc-voice --wav-input --scenario companion/scenarios/gonogo_notepad.txt --report report.json
```

`companion/scenarios/*.txt` lists the steps (see `owc_voice/scenario.py`). `companion/tools/make_wavs.ps1`
regenerates the spoken fixtures with the Windows speech synthesizer.

The Jira and chat scenarios (`hero_jira.txt`, `hero_jira_de.txt`, `chat_send.txt`) run against the
local demo fixtures and check their log. Start them first, from the repository root:

```powershell
uv run python fixtures/serve.py
uv run --project companion owc-voice --wav-input --no-whisper `
  --jira-search-url "http://127.0.0.1:8770/jira/?q={query}" --scenario companion/scenarios/hero_jira.txt --report hero.json
```

## Known limits

- Esc twice and the hotkey are tested with synthetic key presses only. While the AI holds the
  desktop, Windows-MCP swallows physical keys. Esc twice is read through Raw Input, which Windows-MCP
  itself relies on to see physical mouse movement through its hooks. That a physical Esc gets through
  the same way is expected but not yet verified.
- While the AI holds the desktop, Windows-MCP swallows a physical click (on the pop-up too) and never
  replays it; a click alone does not take the desktop back. Moving the mouse (about 500 device
  units) or Ctrl+Alt+Shift+Backspace does, and that stops the run. Taking over was tested only in
  code (Windows-MCP ignores injected input for it); try it physically once before a demo. The
  pop-up hands control back before showing Allow/Deny, so those clicks are never swallowed.
- A standalone `.exe` is not built yet. PyInstaller (`--onedir`, with `vosk`, `ctranslate2` and
  `onnxruntime` binaries collected) is the planned route.
