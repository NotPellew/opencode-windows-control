"""Offline demo fixtures for the desktop agent: a Jira-like tracker, a Teams-like chat and two games.

Python standard library only. Binds 127.0.0.1 and never contacts anything external.

    uv run python fixtures/serve.py            # http://127.0.0.1:8770/
    uv run python fixtures/reset.py            # or: POST http://127.0.0.1:8770/reset

Every state change, and every ticket view and search, is appended to <state-dir>/log.jsonl, so a
benchmark can check what happened without trusting the agent's own report.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import html
import json
import os
import random
import re
import socket
import sys
import threading
import time
import unicodedata
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
STATIC_DIR = HERE / "static"
DEFAULT_STATE_DIR = HERE / "state"
HOST = "127.0.0.1"
DEFAULT_PORT = 8770
SEED = 2048  # 2048 tiles come from random.Random(f"{SEED}:{game}:{move}"): same after every reset
OWNER = "me"  # contact id of the self-chat "Yannic (Du)"
MAX_MESSAGE = 2000

STATIC_FILES = {"style.css": "text/css; charset=utf-8", "game.js": "text/javascript; charset=utf-8"}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def fold(text: str) -> str:
    """Lower-case and drop accents, so "hangt" finds "hängt" and "MULLER" finds "Müller"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# ---------------------------------------------------------------- 2048

DIRECTIONS = ("up", "down", "left", "right")
_LINES = {
    "left": [[(r, c) for c in range(4)] for r in range(4)],
    "right": [[(r, c) for c in reversed(range(4))] for r in range(4)],
    "up": [[(r, c) for r in range(4)] for c in range(4)],
    "down": [[(r, c) for r in reversed(range(4))] for c in range(4)],
}


def _spawn(board: list[list[int]], rng: random.Random) -> None:
    empty = [(r, c) for r in range(4) for c in range(4) if board[r][c] == 0]
    if empty:
        r, c = rng.choice(empty)
        board[r][c] = 4 if rng.random() < 0.1 else 2


def new_2048(game: int) -> dict:
    board = [[0] * 4 for _ in range(4)]
    rng = random.Random(f"{SEED}:{game}:0")
    _spawn(board, rng)
    _spawn(board, rng)
    return {"game": game, "board": board, "score": 0, "moves": 0, "won": False, "over": False}


def _can_move(board: list[list[int]]) -> bool:
    for r in range(4):
        for c in range(4):
            v = board[r][c]
            if v == 0 or (c < 3 and board[r][c + 1] == v) or (r < 3 and board[r + 1][c] == v):
                return True
    return False


def move_2048(st: dict, direction: str) -> bool:
    """Slide and merge in place. Returns False (and changes nothing) when no tile can move."""
    board = st["board"]
    new = [row[:] for row in board]
    gained = 0
    for line in _LINES[direction]:
        values = [board[r][c] for r, c in line if board[r][c]]
        merged: list[int] = []
        i = 0
        while i < len(values):
            if i + 1 < len(values) and values[i] == values[i + 1]:
                merged.append(values[i] * 2)
                gained += values[i] * 2
                i += 2
            else:
                merged.append(values[i])
                i += 1
        merged += [0] * (4 - len(merged))
        for (r, c), v in zip(line, merged):
            new[r][c] = v
    if new == board:
        return False
    st["moves"] += 1
    _spawn(new, random.Random(f"{SEED}:{st['game']}:{st['moves']}"))
    st["board"] = new
    st["score"] += gained
    st["won"] = st["won"] or any(v >= 2048 for row in new for v in row)
    st["over"] = not _can_move(new)
    return True


# ---------------------------------------------------------------- tic-tac-toe

CELL_NAMES = ("oben links", "oben Mitte", "oben rechts", "Mitte links", "Mitte", "Mitte rechts",
              "unten links", "unten Mitte", "unten rechts")
WIN_LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
TTT_STATUS_TEXT = {
    "playing": "Du bist am Zug (X).",
    "won": "Du hast gewonnen!",
    "lost": "Der Computer hat gewonnen.",
    "draw": "Unentschieden.",
}


def new_ttt(game: int) -> dict:
    return {"game": game, "board": [""] * 9, "status": "playing"}


def _winner(board: list[str]) -> str:
    for a, b, c in WIN_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return ""


def _computer_cell(board: list[str]) -> int:
    """Win if possible, else block, else centre, corners, sides. Deterministic."""
    free = [i for i in range(9) if not board[i]]
    for mark in ("O", "X"):
        for i in free:
            trial = board[:]
            trial[i] = mark
            if _winner(trial) == mark:
                return i
    for i in (4, 0, 2, 6, 8, 1, 3, 5, 7):
        if i in free:
            return i
    raise ValueError("board is full")


def _ttt_status(board: list[str]) -> str:
    w = _winner(board)
    if w:
        return "won" if w == "X" else "lost"
    return "draw" if all(board) else "playing"


def move_ttt(st: dict, cell: int) -> int | None:
    """Player X takes cell (0-8), then the computer answers. Returns the computer's cell or None."""
    board = st["board"]
    board[cell] = "X"
    st["status"] = _ttt_status(board)
    if st["status"] != "playing":
        return None
    reply = _computer_cell(board)
    board[reply] = "O"
    st["status"] = _ttt_status(board)
    return reply


# ---------------------------------------------------------------- state


class Store:
    """All mutable state, persisted to state.json, plus the append-only log.jsonl."""

    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_path = state_dir / "state.json"
        self.log_path = state_dir / "log.jsonl"
        self.lock = threading.Lock()
        tickets = json.loads((DATA_DIR / "tickets.json").read_text(encoding="utf-8"))
        self.tickets: dict[str, dict] = {t["key"]: t for t in tickets}
        chat = json.loads((DATA_DIR / "chat.json").read_text(encoding="utf-8"))
        self.contacts: dict[str, dict] = {c["id"]: c for c in chat["contacts"]}
        self.seed_conversations: dict[str, list] = chat["conversations"]
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        else:
            self.reset()

    def fresh(self) -> dict:
        return {
            "seq": 0,
            "chat": {cid: copy.deepcopy(self.seed_conversations.get(cid, [])) for cid in self.contacts},
            "game2048": new_2048(1),
            "tictactoe": new_ttt(1),
        }

    def reset(self) -> None:
        self.state = self.fresh()
        self.log_path.write_text("", encoding="utf-8")
        self.log({"app": "fixtures", "action": "reset"})

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        for attempt in range(40):  # a reader or virus scanner holding state.json blocks os.replace on Windows
            try:
                os.replace(tmp, self.state_path)
                return
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.05)

    def log(self, entry: dict) -> None:
        """Append one entry and persist state. Callers hold self.lock (or are in __init__)."""
        self.state["seq"] += 1
        record = {"seq": self.state["seq"],
                  "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
                  **entry}
        self.save()  # state first: a log entry is only written for a change that is saved
        with self.log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def read_log(self) -> list[dict]:
        with self.log_path.open(encoding="utf-8", newline="\n") as f:  # not splitlines(): U+2028 may sit in a text
            return [json.loads(line) for line in f if line.strip()]

    def search_tickets(self, query: str) -> list[dict]:
        terms = fold(query).split()
        results = []
        for t in self.tickets.values():
            hay = fold(" ".join([t["key"], t["summary"], t["description"], t["status"], t["assignee"],
                                 t["priority"], " ".join(t["labels"])]))
            if all(term in hay for term in terms):
                results.append(t)
        return results

    def search_contacts(self, query: str) -> list[dict]:
        terms = fold(query).split()
        return [c for c in self.contacts.values()
                if all(term in fold(c["name"] + " " + c["role"]) for term in terms)]


# ---------------------------------------------------------------- HTML


def page(title: str, body: str, *, app: str, lang: str = "de", script: str = "") -> str:
    links = [("/jira/", "Jira", "jira"), ("/chat/", "Chat", "chat"), ("/game/", "Spiele", "game")]
    nav = "".join(
        f'<a href="{href}"{" aria-current=\"page\"" if key == app else ""}>{label}</a>'
        for href, label, key in links)
    js = f'<script src="/static/{script}" defer></script>' if script else ""
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/static/style.css">
{js}
</head>
<body class="app-{app}">
<header class="topbar"><a class="home" href="/">Demo</a><nav aria-label="Apps">{nav}</nav></header>
<main id="main">
{body}
</main>
</body>
</html>
"""


def render_home() -> str:
    body = """<h1>Demo-Fixtures</h1>
<p>Offline-Testseiten für den Desktop-Agenten. Nichts hier verlässt diesen Rechner.</p>
<ul class="cards">
<li><a href="/jira/">Jira</a> <span>Tickets suchen und öffnen</span></li>
<li><a href="/chat/">Chat</a> <span>Nachrichten an Kontakte senden</span></li>
<li><a href="/game/">Spiele</a> <span>2048 und Tic-Tac-Toe</span></li>
</ul>"""
    return page("Demo-Fixtures", body, app="")


def _ticket_search_form(query: str, autofocus: bool) -> str:
    af = " autofocus" if autofocus else ""
    return f"""<form class="search" role="search" action="/jira/" method="get">
<label for="q">Search tickets</label>
<input id="q" name="q" type="search" value="{esc(query)}" placeholder="Search tickets" autocomplete="off"{af}>
<button type="submit">Search</button>
</form>"""


def _status_class(status: str) -> str:
    return "status-" + re.sub(r"[^a-z]+", "-", status.lower()).strip("-")


def render_jira_list(query: str, results: list[dict]) -> str:
    if query.strip():
        heading = f"{len(results)} {'result' if len(results) == 1 else 'results'} for “{esc(query.strip())}”"
    else:
        heading = f"All tickets ({len(results)})"
    if results:
        items = "\n".join(
            f'<li><a href="/jira/browse/{esc(t["key"])}">{esc(t["key"])}: {esc(t["summary"])}</a>'
            f' <span class="badge {_status_class(t["status"])}">{esc(t["status"])}</span>'
            f' <span class="meta">Assignee: {esc(t["assignee"])} · Priority: {esc(t["priority"])}</span></li>'
            for t in results)
        listing = f'<ul class="results" aria-label="Search results">\n{items}\n</ul>'
    else:
        listing = '<p class="empty">No tickets found. Try another search term.</p>'
    body = f"""<h1>DEMO project – Issues</h1>
{_ticket_search_form(query, autofocus=True)}
<h2 id="results-heading">{heading}</h2>
{listing}"""
    title = f"Search: {query.strip()} - Demo Jira" if query.strip() else "Issues - Demo Jira"
    return page(title, body, app="jira", lang="en")


def render_ticket(t: dict) -> str:
    labels = ", ".join(t["labels"]) or "None"
    body = f"""<nav aria-label="Breadcrumb" class="crumbs"><a href="/jira/">Back to all tickets</a> / DEMO / {esc(t["key"])}</nav>
{_ticket_search_form("", autofocus=False)}
<article class="ticket" aria-labelledby="ticket-title">
<h1 id="ticket-title">{esc(t["key"])}: {esc(t["summary"])}</h1>
<dl class="fields">
<dt>Key</dt><dd id="ticket-key">{esc(t["key"])}</dd>
<dt>Status</dt><dd><span class="badge {_status_class(t["status"])}">{esc(t["status"])}</span></dd>
<dt>Assignee</dt><dd>{esc(t["assignee"])}</dd>
<dt>Reporter</dt><dd>{esc(t["reporter"])}</dd>
<dt>Priority</dt><dd>{esc(t["priority"])}</dd>
<dt>Created</dt><dd>{esc(t["created"])}</dd>
<dt>Labels</dt><dd>{esc(labels)}</dd>
</dl>
<h2>Description</h2>
<p class="description">{esc(t["description"])}</p>
</article>"""
    return page(f"[{t['key']}] {t['summary']} - Demo Jira", body, app="jira", lang="en")


def render_not_found(message: str) -> str:
    return page("Nicht gefunden", f'<h1>Nicht gefunden</h1>\n<p>{esc(message)}</p>\n<p><a href="/">Zur Startseite</a></p>',
                app="")


def render_chat(store: Store, query: str, active: str | None, error: str = "") -> str:
    contacts = store.search_contacts(query) if query.strip() else list(store.contacts.values())
    items = "\n".join(
        f'<li><a href="/chat/c/{esc(c["id"])}"{" aria-current=\"page\"" if c["id"] == active else ""}>'
        f'{esc(c["name"])} <span class="role">({esc(c["role"])})</span></a></li>'
        for c in contacts)
    if query.strip():
        found = f"{len(contacts)} {'Person' if len(contacts) == 1 else 'Personen'} gefunden für „{esc(query.strip())}“"
    else:
        found = "Alle Chats"
    contact_list = (f'<ul class="contacts" aria-label="Chats">\n{items}\n</ul>' if contacts
                    else '<p class="empty">Keine Personen gefunden.</p>')
    sidebar = f"""<aside class="sidebar" aria-label="Chatliste">
<form class="search" role="search" action="/chat/" method="get">
<label for="people">Personen suchen</label>
<input id="people" name="q" type="search" value="{esc(query)}" placeholder="Personen suchen" autocomplete="off">
<button type="submit">Suchen</button>
</form>
<h2>{found}</h2>
{contact_list}
</aside>"""
    if active is None:
        pane = '<section class="conversation"><h1>Chat</h1><p class="empty">Wähle links einen Chat aus oder suche eine Person.</p></section>'
        title = "Chat"
    else:
        contact = store.contacts[active]
        msgs = store.state["chat"][active]
        rendered = []
        for i, m in enumerate(msgs):
            mine = m["from"] == OWNER
            sender = "Du" if mine else store.contacts[m["from"]]["name"]
            last = ' id="latest"' if i == len(msgs) - 1 else ""
            rendered.append(
                f'<li class="msg{" mine" if mine else ""}"{last}><p class="meta"><strong>{esc(sender)}</strong>'
                f' <time>{esc(m["time"])}</time></p><p class="text">{esc(m["text"])}</p></li>')
        history = ("\n".join(rendered) if rendered
                   else '<li class="empty">Noch keine Nachrichten. Schreib die erste!</li>')
        err = f'<p class="error" role="alert">{esc(error)}</p>' if error else ""
        pane = f"""<section class="conversation" aria-labelledby="chat-title">
<h1 id="chat-title">{esc(contact["name"])}</h1>
<p class="role">{esc(contact["role"])}</p>
<ol class="messages" role="log" aria-label="Nachrichten mit {esc(contact["name"])}">
{history}
</ol>
{err}
<form class="compose" action="/chat/c/{esc(active)}/send" method="post">
<label for="message">Nachricht an {esc(contact["name"])}</label>
<input id="message" name="text" type="text" maxlength="{MAX_MESSAGE}" placeholder="Nachricht eingeben" autocomplete="off" autofocus>
<button type="submit">Senden</button>
</form>
</section>"""
        title = f"{contact['name']} | Chat"
    return page(title, f'<div class="chat-layout">\n{sidebar}\n{pane}\n</div>', app="chat")


def render_game_hub() -> str:
    body = """<h1>Spiele</h1>
<ul class="cards">
<li><a href="/game/2048/">2048</a> <span>Pfeiltasten oder Richtungs-Buttons</span></li>
<li><a href="/game/tictactoe/">Tic-Tac-Toe</a> <span>Gegen den Computer, Tasten 1–9 oder klicken</span></li>
</ul>"""
    return page("Spiele", body, app="game")


def render_2048(st: dict) -> str:
    rows = []
    for r, row in enumerate(st["board"]):
        cells = "".join(
            f'<td class="tile t{v}" tabindex="0" aria-label="Reihe {r + 1}, Spalte {c + 1}: {v if v else "leer"}">{v if v else ""}</td>'
            for c, v in enumerate(row))
        rows.append(f"<tr>{cells}</tr>")
    # Windows-MCP skips plain table cells, so the board is also spelled out as text, row by row.
    row_text = "".join(
        f'<li>Reihe {r + 1}: {", ".join(str(v) if v else "leer" for v in row)}</li>' for r, row in enumerate(st["board"]))
    if st["over"]:
        result = "Spiel vorbei. Keine Züge mehr möglich."
    elif st["won"]:
        result = "2048 erreicht! Du kannst weiterspielen."
    else:
        result = "Spiel läuft."
    buttons = "".join(
        f'<button type="submit" name="dir" value="{d}">{label}</button>'
        for d, label in (("up", "Nach oben"), ("left", "Nach links"), ("right", "Nach rechts"), ("down", "Nach unten")))
    body = f"""<h1>2048</h1>
<div id="game-2048">
<p id="score" class="score" role="status" aria-live="polite">Punkte: {st["score"]} · Züge: {st["moves"]} · {result}</p>
<table class="board" aria-label="Spielfeld 4 mal 4"><tbody>
{"".join(rows)}
</tbody></table>
<ul class="rows" aria-label="Spielfeld als Text">{row_text}</ul>
<form class="controls" action="/game/2048/move" method="post" aria-label="Richtung">{buttons}</form>
</div>
<form action="/game/2048/new" method="post"><button type="submit">Neues Spiel</button></form>
<p class="hint">Steuerung: Pfeiltasten oder die Richtungs-Buttons. Gleiche Zahlen verschmelzen.</p>"""
    return page(f"2048 – Punkte {st['score']}", body, app="game", script="game.js")


def render_ttt(st: dict, error: str = "") -> str:
    over = st["status"] != "playing"
    cells = []
    for i, mark in enumerate(st["board"]):
        # Never disabled or aria-disabled: Windows-MCP leaves those out of Snapshot, which would hide the board.
        # A click on a taken cell is answered with an error message and logged as "rejected".
        disabled = " taken" if mark or over else ""
        label = f"Feld {i + 1}, {CELL_NAMES[i]}: {mark or 'leer'}"
        cells.append(f'<button type="submit" name="cell" value="{i + 1}" class="cell{disabled}" aria-label="{esc(label)}">{mark}</button>')
    err = f'<p class="error" role="alert">{esc(error)}</p>' if error else ""
    body = f"""<h1>Tic-Tac-Toe</h1>
<p id="result" class="score" role="status" aria-live="polite">{TTT_STATUS_TEXT[st["status"]]}</p>
{err}
<form class="ttt" action="/game/tictactoe/move" method="post" aria-label="Spielfeld">
{"".join(cells)}
</form>
<form action="/game/tictactoe/new" method="post"><button type="submit">Neues Spiel</button></form>
<p class="hint">Du spielst X, der Computer O. Felder 1–9 von oben links nach unten rechts; Tasten 1–9 setzen ein X.</p>"""
    return page(f"Tic-Tac-Toe – {TTT_STATUS_TEXT[st['status']]}", body, app="game", script="game.js")


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    store: Store  # set on the subclass made by make_server
    server_version = "DemoFixtures/1"

    # -- helpers

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, text: str, status: int = HTTPStatus.OK) -> None:
        self._send(status, text.encode("utf-8"), "text/html; charset=utf-8")

    def _json(self, data: object, status: int = HTTPStatus.OK) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _wants_json(self) -> bool:
        return "application/json" in self.headers.get("Accept", "") or \
            self.headers.get("Content-Type", "").startswith("application/json")

    def _form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024:
            raise ValueError("body too large")
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        if self.headers.get("Content-Type", "").startswith("application/json"):
            data = json.loads(raw or "{}")
            if not isinstance(data, dict) or not all(isinstance(v, (str, int)) and not isinstance(v, bool)
                                                     for v in data.values()):
                raise ValueError("JSON body must be an object of strings or numbers")
            form = {str(k): str(v) for k, v in data.items()}
        else:
            form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True, errors="strict").items()}
        for value in form.values():
            value.encode("utf-8")  # rejects lone surrogates from JSON escapes such as "\ud800"
        return form

    def _is_prefetch(self) -> bool:
        """HEAD and browser prefetches are not visits, so they are not logged."""
        if self.command != "GET":
            return True
        purpose = (self.headers.get("Sec-Purpose", "") + self.headers.get("Purpose", "")).lower()
        return "prefetch" in purpose or "prerender" in purpose

    def _bad_request(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        if self._wants_json():
            self._json({"error": message}, status)
        else:
            self._html(page("Fehler", f"<h1>Fehler</h1><p>{esc(message)}</p>", app=""), status)

    def log_message(self, fmt: str, *args: object) -> None:  # quieter access log
        sys.stderr.write(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}\n")

    # -- GET

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(url.query, keep_blank_values=True).items()}
        store = self.store

        if path == "/":
            return self._html(render_home())
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path in ("/jira", "/chat", "/game", "/game/2048", "/game/tictactoe"):
            return self._redirect(path + "/" + (f"?{url.query}" if url.query else ""))

        if path == "/jira/":
            query = qs.get("q", "")
            with store.lock:
                results = store.search_tickets(query) if query.strip() else list(store.tickets.values())
                if query.strip() and not self._is_prefetch():
                    store.log({"app": "jira", "action": "search", "q": query,
                               "results": [t["key"] for t in results]})
            return self._html(render_jira_list(query, results))
        m = re.fullmatch(r"/jira/browse/([A-Za-z]+-\d+)", path)
        if m:
            key = m.group(1).upper()
            ticket = store.tickets.get(key)
            if ticket is None:
                return self._html(render_not_found(f"Ticket {key} gibt es nicht."), HTTPStatus.NOT_FOUND)
            if m.group(1) != key:
                return self._redirect(f"/jira/browse/{key}")
            if not self._is_prefetch():
                with store.lock:
                    store.log({"app": "jira", "action": "view", "key": key})
            return self._html(render_ticket(ticket))

        if path == "/chat/":
            with store.lock:
                return self._html(render_chat(store, qs.get("q", ""), None))
        m = re.fullmatch(r"/chat/c/([a-z0-9-]+)", path)
        if m:
            if m.group(1) not in store.contacts:
                return self._html(render_not_found("Diesen Chat gibt es nicht."), HTTPStatus.NOT_FOUND)
            with store.lock:
                return self._html(render_chat(store, qs.get("q", ""), m.group(1), qs.get("error", "")))

        if path == "/game/":
            return self._html(render_game_hub())
        if path == "/game/2048/":
            with store.lock:
                return self._html(render_2048(store.state["game2048"]))
        if path == "/game/tictactoe/":
            with store.lock:
                return self._html(render_ttt(store.state["tictactoe"], qs.get("error", "")))

        if path == "/api/state":
            with store.lock:
                return self._json(store.state)
        if path == "/api/log":
            with store.lock:
                return self._json(store.read_log())
        if path == "/api/tickets":
            return self._json(list(store.tickets.values()))

        return self._html(render_not_found(f"Die Seite {path} gibt es nicht."), HTTPStatus.NOT_FOUND)

    def _static(self, name: str) -> None:
        if name not in STATIC_FILES:  # allowlist before touching the filesystem
            return self._html(render_not_found("Datei nicht gefunden."), HTTPStatus.NOT_FOUND)
        self._send(HTTPStatus.OK, (STATIC_DIR / name).read_bytes(), STATIC_FILES[name])

    # -- POST

    def do_POST(self) -> None:
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        try:
            form = self._form()
        except (ValueError, UnicodeDecodeError) as exc:
            return self._bad_request(f"Ungültige Anfrage: {exc}")
        store = self.store

        if path == "/reset":
            with store.lock:
                store.reset()
            return self._json({"ok": True}) if self._wants_json() or "text/html" not in self.headers.get("Accept", "") \
                else self._redirect("/")

        m = re.fullmatch(r"/chat/c/([a-z0-9-]+)/send", path)
        if m:
            cid = m.group(1)
            if cid not in store.contacts:
                return self._bad_request("Diesen Chat gibt es nicht.", HTTPStatus.NOT_FOUND)
            text = form.get("text", "").strip()
            if not text or len(text) > MAX_MESSAGE:
                message = "Die Nachricht ist leer." if not text else f"Höchstens {MAX_MESSAGE} Zeichen."
                if self._wants_json():
                    return self._json({"error": message}, HTTPStatus.BAD_REQUEST)
                return self._redirect(f"/chat/c/{cid}?error={urllib.parse.quote(message)}")
            msg = {"from": OWNER, "time": datetime.datetime.now().strftime("%H:%M"), "text": text}
            with store.lock:
                store.state["chat"][cid].append(msg)
                store.log({"app": "chat", "action": "send", "to": cid, "to_name": store.contacts[cid]["name"],
                           "text": text})
            return self._json({"ok": True, "message": msg}) if self._wants_json() \
                else self._redirect(f"/chat/c/{cid}#latest")

        if path == "/game/2048/move":
            direction = form.get("dir", "")
            if direction not in DIRECTIONS:
                return self._bad_request(f"Richtung muss eine von {', '.join(DIRECTIONS)} sein.")
            with store.lock:
                st = store.state["game2048"]
                changed = False if st["over"] else move_2048(st, direction)
                store.log({"app": "game", "game": "2048", "action": "move", "dir": direction, "changed": changed,
                           "score": st["score"], "moves": st["moves"], "over": st["over"], "board": st["board"]})
                snapshot = copy.deepcopy(st)
            return self._json(snapshot) if self._wants_json() else self._redirect("/game/2048/")
        if path == "/game/2048/new":
            with store.lock:
                st = store.state["game2048"] = new_2048(store.state["game2048"]["game"] + 1)
                store.log({"app": "game", "game": "2048", "action": "new", "board": st["board"]})
                snapshot = copy.deepcopy(st)
            return self._json(snapshot) if self._wants_json() else self._redirect("/game/2048/")

        if path == "/game/tictactoe/move":
            raw = form.get("cell", "")
            if not raw.isdigit() or not 1 <= int(raw) <= 9:
                return self._bad_request("Feld muss 1 bis 9 sein.")
            cell = int(raw) - 1
            with store.lock:
                st = store.state["tictactoe"]
                if st["status"] != "playing" or st["board"][cell]:
                    error = "Das Spiel ist vorbei." if st["status"] != "playing" else f"Feld {cell + 1} ist schon belegt."
                    store.log({"app": "game", "game": "tictactoe", "action": "rejected", "cell": cell + 1, "reason": error})
                    if self._wants_json():
                        return self._json({"error": error, **st}, HTTPStatus.CONFLICT)
                    return self._redirect(f"/game/tictactoe/?error={urllib.parse.quote(error)}")
                reply = move_ttt(st, cell)
                store.log({"app": "game", "game": "tictactoe", "action": "move", "cell": cell + 1,
                           "computer_cell": None if reply is None else reply + 1, "status": st["status"],
                           "board": "".join(c or "." for c in st["board"])})
                snapshot = copy.deepcopy(st)
            return self._json(snapshot) if self._wants_json() else self._redirect("/game/tictactoe/")
        if path == "/game/tictactoe/new":
            with store.lock:
                st = store.state["tictactoe"] = new_ttt(store.state["tictactoe"]["game"] + 1)
                store.log({"app": "game", "game": "tictactoe", "action": "new"})
                snapshot = copy.deepcopy(st)
            return self._json(snapshot) if self._wants_json() else self._redirect("/game/tictactoe/")

        return self._bad_request(f"Unbekannte Aktion: {path}", HTTPStatus.NOT_FOUND)


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind the same port silently; fail instead.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def make_server(port: int, state_dir: Path) -> Server:
    handler = type("BoundHandler", (Handler,), {"store": Store(state_dir)})
    return Server((HOST, port), handler)


SERVER_MARKER = "server.json"


def running_port(state_dir: Path) -> int | None:
    """Port of a live server using state_dir, from its marker file; None if none answers."""
    try:
        port = int(json.loads((state_dir / SERVER_MARKER).read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        socket.create_connection((HOST, port), timeout=2).close()
    except OSError:
        return None
    return port


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port on {HOST} (default {DEFAULT_PORT})")
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR,
                        help="where state.json and log.jsonl live (default: fixtures/state)")
    args = parser.parse_args()
    marker = args.state_dir / SERVER_MARKER
    running = running_port(args.state_dir)
    if running is not None:
        sys.exit(f"A fixture server already uses {args.state_dir} on port {running}.")
    try:
        server = make_server(args.port, args.state_dir)
    except OSError as exc:
        sys.exit(f"Cannot listen on {HOST}:{args.port}: {exc}")
    port = server.server_address[1]
    marker.write_text(json.dumps({"port": port}), encoding="utf-8")  # reset.py finds the server through this
    print(f"Demo fixtures on http://{HOST}:{port}/  (log: {args.state_dir / 'log.jsonl'})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        marker.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
