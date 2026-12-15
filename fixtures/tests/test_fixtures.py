"""Starts the fixture server on a free port with a temporary state dir and checks behaviour over HTTP.

    uv run python -m unittest discover -s fixtures/tests -v
    uv run --with pytest pytest fixtures/tests        # also works
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FIXTURES))
import serve  # noqa: E402


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # type: ignore[override]
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status: int, headers, body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.text = body.decode("utf-8")

    def json(self):
        return json.loads(self.text)


class A11yAudit(HTMLParser):
    """Collects named controls and flags controls without an accessible name."""

    def __init__(self) -> None:
        super().__init__()
        self.labels: set[str] = set()
        self.inputs: list[dict] = []
        self.buttons: list[dict] = []
        self.links: list[str] = []
        self._button: dict | None = None
        self._link: list[str] | None = None
        self.title = ""
        self._in_title = False
        self.headings: list[str] = []
        self._heading: list[str] | None = None
        self.urls: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for key in ("src", "href", "action"):
            if a.get(key):
                self.urls.append(a[key])
        if tag == "label" and a.get("for"):
            self.labels.add(a["for"])
        elif tag == "input":
            self.inputs.append(a)
        elif tag == "button":
            self._button = {"attrs": a, "text": ""}
        elif tag == "a":
            self._link = []
        elif tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2"):
            self._heading = []

    def handle_endtag(self, tag):
        if tag == "button" and self._button is not None:
            self.buttons.append(self._button)
            self._button = None
        elif tag == "a" and self._link is not None:
            self.links.append("".join(self._link).strip())
            self._link = None
        elif tag == "title":
            self._in_title = False
        elif tag in ("h1", "h2") and self._heading is not None:
            self.headings.append("".join(self._heading).strip())
            self._heading = None

    def handle_data(self, data):
        if self._button is not None:
            self._button["text"] += data
        if self._link is not None:
            self._link.append(data)
        if self._in_title:
            self.title += data
        if self._heading is not None:
            self._heading.append(data)

    def unnamed(self) -> list[str]:
        problems = [f"input {i}" for i in self.inputs
                    if i.get("type") != "hidden" and not i.get("aria-label") and i.get("id") not in self.labels]
        problems += [f"button {b['attrs']}" for b in self.buttons
                     if not b["text"].strip() and not b["attrs"].get("aria-label")]
        problems += ["empty link" for name in self.links if not name]
        return problems


def audit(text: str) -> A11yAudit:
    parser = A11yAudit()
    parser.feed(text)
    return parser


class FixtureServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.state_dir = Path(cls.tmp.name)
        cls.port = free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [sys.executable, str(FIXTURES / "serve.py"), "--port", str(cls.port), "--state-dir", str(cls.state_dir)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        deadline = time.time() + 15
        while True:
            try:
                urllib.request.urlopen(cls.base + "/", timeout=1).close()
                break
            except OSError:
                if time.time() > deadline or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("fixture server did not start")
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        cls.proc.wait(timeout=10)
        if cls.proc.stdout:
            cls.proc.stdout.close()
        cls.tmp.cleanup()

    def setUp(self) -> None:
        self.post("/reset")

    # -- helpers

    def request(self, method: str, path: str, data: dict | None = None, accept: str = "text/html") -> Response:
        body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else (b"" if method == "POST" else None)
        req = urllib.request.Request(self.base + path, data=body, method=method, headers={"Accept": accept})
        if body is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with OPENER.open(req, timeout=10) as res:
                return Response(res.status, res.headers, res.read())
        except urllib.error.HTTPError as err:
            with err:
                return Response(err.code, err.headers, err.read())

    def get(self, path: str) -> Response:
        return self.request("GET", path)

    def post(self, path: str, data: dict | None = None, accept: str = "application/json") -> Response:
        return self.request("POST", path, data, accept)

    def log(self) -> list[dict]:
        lines = (self.state_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def state(self) -> dict:
        return self.get("/api/state").json()

    # -- Jira

    def test_search_finds_tickets_by_topic(self) -> None:
        cases = [
            ("vpn", ["DEMO-101", "DEMO-117"]),
            ("VPN homeoffice", ["DEMO-117"]),
            ("hangt", ["DEMO-105"]),  # accents are ignored: finds "hängt"
            ("Druckerwarteschlange", ["DEMO-105"]),
            ("login timeout", ["DEMO-108", "DEMO-123"]),
            ("DEMO-123", ["DEMO-123"]),
            ("zzz-nothing", []),
        ]
        for query, keys in cases:
            with self.subTest(query=query):
                res = self.get("/jira/?" + urllib.parse.urlencode({"q": query}))
                self.assertEqual(res.status, 200)
                links = [name.split(":")[0] for name in audit(res.text).links if name.startswith("DEMO-")]
                self.assertEqual(sorted(links), keys)
                self.assertEqual(self.log()[-1], {**self.log()[-1], "app": "jira", "action": "search",
                                                  "q": query, "results": keys})

    def test_empty_search_lists_all_thirty_tickets(self) -> None:
        page = audit(self.get("/jira/").text)
        self.assertEqual(len([n for n in page.links if n.startswith("DEMO-")]), 30)
        self.assertIn("All tickets (30)", page.headings)

    def test_ticket_page_shows_key_in_url_title_and_heading(self) -> None:
        res = self.get("/jira/browse/DEMO-123")
        self.assertEqual(res.status, 200)
        page = audit(res.text)
        self.assertTrue(page.title.startswith("[DEMO-123] Login page timeout"))
        self.assertIn("DEMO-123: Login page timeout", page.headings)
        for field in ("Status", "Assignee", "Description", "Open", "Sofia Lindqvist", "504 Gateway Timeout"):
            self.assertIn(field, res.text)
        self.assertEqual(self.log()[-1]["action"], "view")
        self.assertEqual(self.log()[-1]["key"], "DEMO-123")

    def test_ticket_key_is_case_insensitive_and_unknown_keys_are_404(self) -> None:
        res = self.get("/jira/browse/demo-105")
        self.assertEqual((res.status, res.headers["Location"]), (303, "/jira/browse/DEMO-105"))
        self.assertEqual(self.get("/jira/browse/DEMO-999").status, 404)

    def test_prefetch_and_head_are_not_logged(self) -> None:
        for method, headers in (("GET", {"Sec-Purpose": "prefetch"}), ("GET", {"Purpose": "prefetch"}), ("HEAD", {})):
            for path in ("/jira/browse/DEMO-101", "/jira/?q=vpn"):
                with self.subTest(method=method, headers=headers, path=path):
                    req = urllib.request.Request(self.base + path, method=method, headers=headers)
                    OPENER.open(req, timeout=10).close()
                    self.assertEqual([e["action"] for e in self.log()], ["reset"])

    def test_redirect_to_trailing_slash_keeps_the_query(self) -> None:
        for path, location in (("/jira?q=vpn", "/jira/?q=vpn"), ("/chat?q=anna", "/chat/?q=anna"), ("/game", "/game/")):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).headers["Location"], location)

    # -- Chat

    def test_sending_a_message_logs_it_and_shows_it(self) -> None:
        res = self.post("/chat/c/anna-becker/send", {"text": "Hallo Anna, der Drucker hängt wieder."}, accept="text/html")
        self.assertEqual((res.status, res.headers["Location"]), (303, "/chat/c/anna-becker#latest"))
        entry = self.log()[-1]
        self.assertEqual({k: entry[k] for k in ("app", "action", "to", "to_name", "text")},
                         {"app": "chat", "action": "send", "to": "anna-becker", "to_name": "Anna Becker",
                          "text": "Hallo Anna, der Drucker hängt wieder."})
        page = self.get("/chat/c/anna-becker").text
        self.assertIn("Hallo Anna, der Drucker hängt wieder.", page)
        self.assertEqual(self.get("/chat/c/anna-berger").text.count("der Drucker hängt wieder"), 0)

    def test_self_chat_is_listed_first(self) -> None:
        page = audit(self.get("/chat/").text)
        self.assertTrue(page.links[page.links.index("Jira") + 3].startswith("Yannic (Du)"), page.links)
        res = self.get("/chat/c/me")
        self.assertEqual(audit(res.text).title, "Yannic (Du) | Chat")

    def test_unusual_text_round_trips_through_the_log(self) -> None:
        text = "Zeile\u2028zwei \U0001F600 <b>&amp;</b>"
        self.assertEqual(self.post("/chat/c/me/send", {"text": text}).status, 200)
        self.assertEqual(self.get("/api/log").json()[-1]["text"], text)
        self.assertIn("&lt;b&gt;&amp;amp;&lt;/b&gt;", self.get("/chat/c/me").text)

    def test_invalid_json_bodies_are_rejected_without_changing_state(self) -> None:
        for body in (b'{"text": "\\ud800"}', b'{"text": null}', b'{"text": ["a"]}', b'[1]', b'{'):
            with self.subTest(body=body):
                req = urllib.request.Request(self.base + "/chat/c/me/send", data=body, method="POST",
                                             headers={"Content-Type": "application/json", "Accept": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    OPENER.open(req, timeout=10)
                caught.exception.close()
                self.assertEqual(caught.exception.code, 400)
        self.assertEqual([e["action"] for e in self.log()], ["reset"])
        self.assertEqual(self.post("/chat/c/me/send", {"text": "noch da"}).status, 200)

    def test_empty_message_is_rejected_and_not_logged(self) -> None:
        res = self.post("/chat/c/me/send", {"text": "   "}, accept="text/html")
        self.assertEqual(res.status, 303)
        self.assertIn("error=", res.headers["Location"])
        self.assertEqual([e["action"] for e in self.log()], ["reset"])
        self.assertEqual(self.post("/chat/c/nobody/send", {"text": "hi"}).status, 404)

    def test_people_search_handles_umlauts_and_near_duplicates(self) -> None:
        cases = [("müller", ["Markus Müller", "Max Müller"]), ("Muller", ["Markus Müller", "Max Müller"]),
                 ("anna", ["Anna Becker", "Anna Berger"]), ("anna buchhaltung", ["Anna Berger"]), ("xyz", [])]
        for query, names in cases:
            with self.subTest(query=query):
                page = self.get("/chat/?" + urllib.parse.urlencode({"q": query})).text
                found = [n.split(" (")[0] for n in audit(page).links if n.split(" (")[0] in
                         {"Markus Müller", "Max Müller", "Anna Becker", "Anna Berger"}]
                self.assertEqual(sorted(found), names)

    # -- Reset

    def test_reset_restores_seed_state_and_clears_log(self) -> None:
        fresh = self.state()
        self.post("/chat/c/me/send", {"text": "Notiz"})
        self.post("/game/2048/move", {"dir": "left"})
        self.post("/game/tictactoe/move", {"cell": "5"})
        self.assertNotEqual(self.state(), {**fresh, "seq": self.state()["seq"]})
        self.post("/reset")
        self.assertEqual({k: v for k, v in self.state().items() if k != "seq"},
                         {k: v for k, v in fresh.items() if k != "seq"})
        self.assertEqual([e["action"] for e in self.log()], ["reset"])

    def test_reset_script_uses_running_server(self) -> None:
        self.post("/chat/c/me/send", {"text": "Notiz"})
        out = subprocess.run([sys.executable, str(FIXTURES / "reset.py"), "--state-dir", str(self.state_dir)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"port {self.port}", out.stdout)  # found the running server, even off the default port
        self.assertEqual([e["action"] for e in self.log()], ["reset"])

    def test_second_server_on_the_same_state_dir_refuses_to_start(self) -> None:
        out = subprocess.run([sys.executable, str(FIXTURES / "serve.py"), "--port", str(free_port()),
                              "--state-dir", str(self.state_dir)], capture_output=True, text=True, timeout=30)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("already uses", out.stderr)

    # -- 2048

    def test_2048_moves_merge_score_and_log(self) -> None:
        start = self.state()["game2048"]
        self.assertEqual(start, serve.new_2048(1))  # deterministic after reset
        moved = self.post("/game/2048/move", {"dir": "left"}).json()
        entry = self.log()[-1]
        self.assertEqual((entry["action"], entry["dir"], entry["board"]), ("move", "left", moved["board"]))
        page = self.get("/game/2048/").text
        self.assertIn(f"Punkte: {moved['score']}", page)
        for r, row in enumerate(moved["board"]):  # the board as text, which Snapshot lists
            self.assertIn(f"<li>Reihe {r + 1}: {', '.join(str(v) if v else 'leer' for v in row)}</li>", page)
        self.assertEqual(self.post("/game/2048/move", {"dir": "diagonal"}).status, 400)

    def test_2048_rules(self) -> None:
        cases = [
            # (row before, direction, row after (before spawn), points)
            ([2, 2, 2, 2], "left", [4, 4, 0, 0], 8),
            ([2, 2, 4, 0], "left", [4, 4, 0, 0], 4),
            ([4, 0, 0, 4], "right", [0, 0, 0, 8], 8),
            ([2, 4, 8, 16], "left", None, 0),  # nothing moves: no new tile, move not counted
        ]
        for row, direction, after, points in cases:
            with self.subTest(row=row, direction=direction):
                st = serve.new_2048(1)
                st["board"] = [row[:], [32, 64, 32, 64], [64, 32, 64, 32], [32, 64, 32, 64]]
                changed = serve.move_2048(st, direction)
                self.assertEqual(changed, after is not None)
                self.assertEqual(st["score"], points)
                if after is not None:
                    kept = [st["board"][0][i] for i, v in enumerate(after) if v]
                    self.assertEqual(kept, [v for v in after if v])
                    self.assertEqual(sum(1 for v in st["board"][0] if v), sum(1 for v in after if v) + 1)  # one new tile
                    self.assertEqual(st["moves"], 1)

    def test_2048_game_over_when_full_and_no_merge(self) -> None:
        st = serve.new_2048(1)
        st["board"] = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 8], [0, 16, 32, 64]]
        self.assertTrue(serve.move_2048(st, "left"))  # the new tile lands at the end of the last row
        self.assertTrue(st["over"])

    # -- Tic-tac-toe

    def test_tictactoe_computer_answers_and_logs(self) -> None:
        st = self.post("/game/tictactoe/move", {"cell": "1"}).json()
        self.assertEqual(st["board"][0], "X")
        self.assertEqual(st["board"][4], "O")  # computer takes the centre
        entry = self.log()[-1]
        self.assertEqual((entry["cell"], entry["computer_cell"], entry["status"]), (1, 5, "playing"))
        page = audit(self.get("/game/tictactoe/").text)
        taken = next(b["attrs"] for b in page.buttons if b["attrs"].get("aria-label") == "Feld 1, oben links: X")
        # Snapshot drops disabled and aria-disabled controls, so taken cells stay plainly enabled.
        self.assertEqual(("aria-disabled" in taken, "disabled" in taken), (False, False))

    def test_tictactoe_rejects_taken_cells(self) -> None:
        self.post("/game/tictactoe/move", {"cell": "1"})
        res = self.post("/game/tictactoe/move", {"cell": "5"})
        self.assertEqual(res.status, 409)
        self.assertEqual(self.log()[-1]["action"], "rejected")
        self.assertEqual(self.post("/game/tictactoe/move", {"cell": "10"}).status, 400)

    def test_tictactoe_outcomes(self) -> None:
        cases = [
            # (board before the player's move, player cell 0-8, status after)
            (["X", "X", "", "O", "O", "", "", "", ""], 2, "won"),
            (["X", "", "", "", "O", "O", "X", "", ""], 1, "lost"),  # computer completes the middle row
            (["X", "O", "X", "X", "O", "O", "O", "X", ""], 8, "draw"),
        ]
        for board, cell, status in cases:
            with self.subTest(board=board, cell=cell):
                st = serve.new_ttt(1)
                st["board"] = board[:]
                serve.move_ttt(st, cell)
                self.assertEqual(st["status"], status)

    def test_tictactoe_computer_blocks(self) -> None:
        st = serve.new_ttt(1)
        st["board"] = ["X", "", "", "", "O", "", "", "", ""]
        self.assertEqual(serve.move_ttt(st, 1), 2)  # X threatens 0-1-2, computer blocks at cell 2

    # -- Every page

    def test_pages_name_every_control_and_load_nothing_external(self) -> None:
        for path in ("/", "/jira/", "/jira/?q=vpn", "/jira/browse/DEMO-101", "/chat/", "/chat/c/me",
                     "/chat/c/tim-krause", "/game/", "/game/2048/", "/game/tictactoe/"):
            with self.subTest(path=path):
                res = self.get(path)
                self.assertEqual(res.status, 200)
                page = audit(res.text)
                self.assertEqual(page.unnamed(), [])
                self.assertTrue(page.title)
                self.assertTrue(page.headings)
                self.assertEqual([u for u in page.urls if not u.startswith(("/", "data:", "#"))], [])
        for name in ("style.css", "game.js"):
            text = (FIXTURES / "static" / name).read_text(encoding="utf-8")
            self.assertNotIn("http", text, name)

    def test_readme_lists_every_ticket(self) -> None:
        readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
        for ticket in json.loads((FIXTURES / "data" / "tickets.json").read_text(encoding="utf-8")):
            self.assertIn(f"{ticket['key']} | {ticket['summary']}", readme)


class ResetWithoutServerTest(unittest.TestCase):
    def test_reset_script_deletes_state_files_when_no_server_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text("{}", encoding="utf-8")
            (state_dir / "log.jsonl").write_text("{}", encoding="utf-8")
            (state_dir / "server.json").write_text(json.dumps({"port": free_port()}), encoding="utf-8")  # stale
            out = subprocess.run([sys.executable, str(FIXTURES / "reset.py"), "--state-dir", str(state_dir)],
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(sorted(p.name for p in state_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
