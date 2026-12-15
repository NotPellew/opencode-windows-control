# Offline demo fixtures

Local stand-ins for a Jira tracker, a Teams-like chat and two games, for testing the `desktop` agent
without touching real accounts. One Python file, standard library only. It binds `127.0.0.1` and never
contacts anything external.

Every page is built from real buttons, inputs, links and headings with accessible names, so Windows-MCP's
`Snapshot` (Windows UI Automation, which in Edge exposes the page's accessibility tree) lists the elements
by name.

## Start and reset

From the repository root:

```powershell
uv run python fixtures/serve.py        # serves http://127.0.0.1:8770/ until Ctrl+C
uv run python fixtures/reset.py        # restore chats, games and the log to the seed state
```

`reset.py` finds the running server through `fixtures/state/server.json` and sends it `POST /reset`; with
no server running it deletes the state files instead. `serve.py` takes `--port` and `--state-dir`, `reset.py`
takes `--state-dir` (default `fixtures/state/`, git-ignored). State survives a server restart until you
reset. A second server on the same state directory refuses to start.

## URLs

| URL | What |
| --- | --- |
| `http://127.0.0.1:8770/` | Start page with links to the three apps |
| `http://127.0.0.1:8770/jira/` | Ticket search (`?q=vpn`) and the list of all 30 tickets |
| `http://127.0.0.1:8770/jira/browse/DEMO-123` | One ticket: key, summary, status, assignee, reporter, priority, description |
| `http://127.0.0.1:8770/chat/` | Contact list, people search (`?q=anna`) |
| `http://127.0.0.1:8770/chat/c/me` | One conversation; compose box "Nachricht an …" and button "Senden" |
| `http://127.0.0.1:8770/game/2048/` | 2048: arrow keys or buttons "Nach oben/links/rechts/unten", "Neues Spiel" |
| `http://127.0.0.1:8770/game/tictactoe/` | Tic-tac-toe against the computer: buttons "Feld 1, oben links: leer" … or keys 1–9 |
| `http://127.0.0.1:8770/api/state` | Current state as JSON |
| `http://127.0.0.1:8770/api/log` | The log as a JSON array |

What makes a result checkable:

- **Jira:** the ticket URL is `/jira/browse/<KEY>` and the window title starts with `[<KEY>] <summary>`.
  Search ignores case and accents (`hangt` finds "hängt") and needs every word to match.
- **Chat:** the window title is `<contact> | Chat`. Enter in the compose box also sends.
- **2048:** the board starts the same after every reset (seeded). Score and moves are shown as
  "Punkte: N · Züge: N". Tiles are named "Reihe 1, Spalte 2: 4" or "…: leer", and the board is also
  spelled out as text, one line per row: "Reihe 1: leer, 4, leer, 2".
- **Tic-tac-toe:** you are X, the computer O and answers at once (wins, else blocks, else centre, corners,
  sides). The result line reads "Du bist am Zug (X).", "Du hast gewonnen!", "Der Computer hat gewonnen."
  or "Unentschieden.". Taken cells stay clickable (Snapshot hides disabled controls); a click on one
  shows an error and is logged as `rejected`.

### Notes for Windows-MCP

- `Snapshot` lists elements of the **focused** window only. An Edge window opened from a script may not
  get focus: switch to it first (`App` with `mode: "switch"` and the page title).
- The first `Snapshot` after a fresh Edge start can miss the page content while Edge builds its
  accessibility tree; a second one a second later has it.

## The log

`fixtures/state/log.jsonl` gets one JSON object per line, numbered by `seq`. A reset empties it and writes
`{"action": "reset"}` as entry 1. Ticket views and searches are logged too, so a benchmark can check which
ticket was opened. These are request events: a reload or Back can log the same view again, and prefetches
and `HEAD` requests are not logged. Score "was DEMO-123 viewed", not "how many views".

| `app` | `action` | Extra fields |
| --- | --- | --- |
| `fixtures` | `reset` | |
| `jira` | `search` | `q`, `results` (keys) |
| `jira` | `view` | `key` |
| `chat` | `send` | `to` (contact id), `to_name`, `text` |
| `game` | `move` (2048) | `game: "2048"`, `dir`, `changed`, `score`, `moves`, `over`, `board` |
| `game` | `move` (tic-tac-toe) | `game: "tictactoe"`, `cell` (1–9), `computer_cell`, `status`, `board` (`"X...O...."`) |
| `game` | `rejected` | `cell`, `reason` (taken cell or finished game) |
| `game` | `new` | `game` |

Example check in PowerShell: `Get-Content fixtures/state/log.jsonl | ConvertFrom-Json | Where-Object action -eq send`.

## Tickets

Near-duplicate pairs, for "no, the other one": DEMO-101 / DEMO-117 (VPN), DEMO-123 / DEMO-108 (login
timeout), DEMO-105 / DEMO-126 (printer), DEMO-110 / DEMO-128 (Outlook calendar), DEMO-114 / DEMO-120
(password reset).

| Key | Summary | Status | Assignee | Language |
| --- | --- | --- | --- | --- |
| DEMO-101 | VPN-Verbindung bricht ab | In Progress | Anna Becker | de |
| DEMO-102 | Beamer im Besprechungsraum Rhein ohne Bild | Open | Jonas Weber | de |
| DEMO-103 | Excel export broken in reporting tool | In Progress | Sofia Lindqvist | en |
| DEMO-104 | Neuer Laptop für Onboarding von Tim Krause | Waiting for customer | Jonas Weber | de |
| DEMO-105 | Druckerwarteschlange hängt | Open | Anna Becker | de |
| DEMO-106 | Teams-Kamera zeigt schwarzes Bild | Open | Unassigned | de |
| DEMO-107 | SAP-Berechtigung für Kostenstellenbericht fehlt | Done | Felix Brandt | de |
| DEMO-108 | Login timeout in the mobile app | In Progress | Sofia Lindqvist | en |
| DEMO-109 | Dark Mode für das Kundenportal | Open | Unassigned | de |
| DEMO-110 | Outlook-Kalender zeigt Termine doppelt an | Open | Anna Becker | de |
| DEMO-111 | Wi-Fi guest network not reachable on 2nd floor | In Progress | Felix Brandt | en |
| DEMO-112 | Rechnungs-PDF zeigt falsche Summen | In Progress | Sofia Lindqvist | de |
| DEMO-113 | Monitor flackert nach Standby | Waiting for customer | Jonas Weber | de |
| DEMO-114 | Passwort-Reset-Mail kommt nicht an | Open | Anna Becker | de |
| DEMO-115 | Backup job fails every night at 02:00 | In Progress | Felix Brandt | en |
| DEMO-116 | Zugang zum Lagerverwaltungssystem für Praktikanten | Done | Jonas Weber | de |
| DEMO-117 | VPN-Verbindung im Homeoffice sehr langsam | Waiting for customer | Anna Becker | de |
| DEMO-118 | Calendar sync with shared room booking fails | Open | Unassigned | en |
| DEMO-119 | Tastatur-Layout wechselt unter Windows von selbst | Open | Jonas Weber | de |
| DEMO-120 | Password reset link expires immediately | In Progress | Sofia Lindqvist | en |
| DEMO-121 | Zertifikat der Intranetseite läuft ab | Open | Felix Brandt | de |
| DEMO-122 | Slow search in the document archive | In Progress | Sofia Lindqvist | en |
| DEMO-123 | Login page timeout | Open | Sofia Lindqvist | en |
| DEMO-124 | Mehrfachanmeldung sperrt Konto in der Zeiterfassung | Done | Felix Brandt | de |
| DEMO-125 | Lizenz für PDF-Editor läuft Ende Dezember aus | Waiting for customer | Unassigned | de |
| DEMO-126 | Drucker im 3. OG druckt nur leere Seiten | In Progress | Jonas Weber | de |
| DEMO-127 | Multi-factor codes arrive too late by SMS | Open | Anna Becker | en |
| DEMO-128 | Outlook calendar invites not syncing to phone | Waiting for customer | Anna Becker | en |
| DEMO-129 | Serverraum: Temperaturwarnung am Montagabend | Done | Felix Brandt | de |
| DEMO-130 | Request: export ticket list as CSV | Open | Unassigned | en |

## Chat contacts

Near-duplicate names: Anna Becker (IT-Support) / Anna Berger (Buchhaltung), Max Müller (Vertrieb) /
Markus Müller (Personalabteilung). The self-chat "Yannic (Du)" is listed first.

| Name | Role | URL | Seeded messages |
| --- | --- | --- | --- |
| Yannic (Du) | Notizen an dich selbst | `/chat/c/me` | 2 |
| Anna Becker | IT-Support | `/chat/c/anna-becker` | 4 |
| Anna Berger | Buchhaltung | `/chat/c/anna-berger` | 3 |
| Max Müller | Vertrieb | `/chat/c/max-mueller` | 3 |
| Markus Müller | Personalabteilung | `/chat/c/markus-mueller` | 2 |
| Lena Schulz | Produktmanagement | `/chat/c/lena-schulz` | 4 |
| Jonas Weber | Haustechnik | `/chat/c/jonas-weber` | 3 |
| Sofia Lindqvist | Entwicklung | `/chat/c/sofia-lindqvist` | 3 |
| Clara Neumann | Office-Management | `/chat/c/clara-neumann` | 3 |
| Tim Krause | Werkstudent | `/chat/c/tim-krause` | 0 |
| Felix Brandt | Systemadministration | `/chat/c/felix-brandt` | 0 |
| Team Plattform | Gruppenchat | `/chat/c/team-plattform` | 5 |

## Tests

```powershell
uv run python -m unittest discover -s fixtures/tests -v
```

They start their own server on a free port with a temporary state directory, so they do not touch a
running demo. Seed data lives in `fixtures/data/`; edit it and the README tables together (a test checks
the ticket table).
