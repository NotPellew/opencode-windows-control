"""The OpenCode client against a fake loopback server, and the SSE line parser."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from owc_voice.config import ModelRef
from owc_voice.opencode import Event, OpenCodeClient, parse_sse_lines

PASSWORD = "test-password"


@pytest.mark.parametrize(
    "lines, payloads",
    [
        (['data: {"a": 1}', ""], [{"a": 1}]),
        (['data:{"a": 1}', ""], [{"a": 1}]),  # no space after the colon
        (['data: {"a":', 'data: 1}', ""], [{"a": 1}]),  # one event over several data lines
        ([": keep-alive", 'data: {"a": 1}', "", ": ping", ""], [{"a": 1}]),  # comments
        (["event: message", "id: 7", 'data: {"a": 1}', ""], [{"a": 1}]),  # other fields ignored
        (['data: {"a": 1}'], [{"a": 1}]),  # no blank line at the end
        (['data: {"a": 1}', "", 'data: {"b": 2}', ""], [{"a": 1}, {"b": 2}]),
        (["data: not json", "", 'data: {"b": 2}', ""], [{"b": 2}]),  # non-JSON skipped
        (["data: not json"], []),  # non-JSON at the end skipped
        (["", "", ""], []),
        ([], []),
    ],
)
def test_parse_sse_lines(lines, payloads):
    assert list(parse_sse_lines(iter(lines))) == payloads


class FakeOpenCode:
    """A loopback HTTP server speaking just enough of the OpenCode v2 API."""

    def __init__(self) -> None:
        self.requests: list[dict] = []  # method, path, query, headers, body
        self.event_connections: list[dict] = []  # scripted, one per /api/event connection
        self.connections_seen = 0
        self.fail_with: int | None = None
        self.inbox = [{"id": "inb_1"}]
        self.permissions = [{"id": "per_1", "action": "desktop_confirm"}]
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # the body of an SSE stream ends when the socket closes

            def log_message(self, *args):
                pass

            def _record(self) -> dict:
                path, _, query = self.path.partition("?")
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                rec = {
                    "method": self.command, "path": path, "query": query,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(raw) if raw else None,
                }
                with outer.lock:
                    outer.requests.append(rec)
                return rec

            def _send(self, body, status=200) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self) -> None:
                rec = self._record()
                path, method = rec["path"], rec["method"]
                if path == "/api/event":
                    return self._events()
                if outer.fail_with:
                    return self._send({"error": "boom"}, outer.fail_with)
                if method == "POST" and path == "/api/session":
                    return self._send({"data": {"id": "ses_1"}})
                if path.endswith("/prompt"):
                    return self._send({"data": {}})
                if path.endswith("/interrupt"):
                    return self._send({"interrupted": True})
                if method == "GET" and path.endswith("/inbox"):
                    return self._send({"data": outer.inbox})
                if method == "GET" and path.endswith("/permission"):
                    return self._send({"data": outer.permissions})
                self._send({})

            def _events(self) -> None:
                with outer.lock:
                    index = outer.connections_seen
                    outer.connections_seen += 1
                    script = outer.event_connections[min(index, len(outer.event_connections) - 1)]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                messages = [{"type": "server.connected", "data": {}}, *script["events"]]
                for msg in messages:
                    self.wfile.write(f"data: {json.dumps(msg)}\n\n".encode())
                    self.wfile.flush()
                if script.get("hold"):
                    outer.stopping.wait()

            do_GET = do_POST = do_PUT = do_DELETE = _route

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True).start()

    def requests_to(self, path_suffix: str) -> list[dict]:
        with self.lock:
            return [r for r in self.requests if r["path"].endswith(path_suffix)]

    def close(self) -> None:
        self.stopping.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    server = FakeOpenCode()
    yield server
    server.close()


@pytest.fixture
def client_factory(fake, tmp_path):
    made: list[OpenCodeClient] = []

    def make(password: str | None = PASSWORD) -> OpenCodeClient:
        client = OpenCodeClient(fake.url, password, tmp_path)
        made.append(client)
        return client

    yield make
    for c in made:
        c.close()


def tool_event(n: int) -> dict:
    return {"type": "session.tool.called", "data": {"sessionID": "ses_1", "id": f"call_{n}", "input": {"n": n}}}


def test_events_reach_the_callback(fake, client_factory, wait_until):
    fake.event_connections = [{"events": [tool_event(1), tool_event(2)], "hold": True}]
    got: list[Event] = []
    client_factory().listen(got.append)
    wait_until(lambda: len(got) >= 2, what="two events")
    assert got == [
        Event("session.tool.called", {"sessionID": "ses_1", "id": "call_1", "input": {"n": 1}}),
        Event("session.tool.called", {"sessionID": "ses_1", "id": "call_2", "input": {"n": 2}}),
    ]
    assert got[0].session_id == "ses_1"


def test_a_dropped_stream_reconnects_and_reports_it(fake, client_factory, wait_until):
    fake.event_connections = [
        {"events": [tool_event(1)], "hold": False},  # the server closes the stream after one event
        {"events": [tool_event(2)], "hold": True},
    ]
    got: list[Event] = []
    reconnects: list[int] = []
    client_factory().listen(got.append, lambda: reconnects.append(1))
    wait_until(lambda: len(got) >= 2, what="the event after the reconnect")
    assert [e.data["input"]["n"] for e in got] == [1, 2]
    assert reconnects == [1]  # the first connection is not a reconnect


def test_the_first_connection_is_not_reported_as_a_reconnect(fake, client_factory, wait_until):
    fake.event_connections = [{"events": [tool_event(1)], "hold": True}]
    got: list[Event] = []
    reconnects: list[int] = []
    client_factory().listen(got.append, lambda: reconnects.append(1))
    wait_until(lambda: got, what="an event")
    assert reconnects == []


def test_basic_auth_is_sent_on_rest_and_event_stream(fake, client_factory, wait_until):
    fake.event_connections = [{"events": [], "hold": True}]
    client = client_factory()
    client.listen(lambda e: None)
    client.create_session("desktop", None, "Voice")
    wait_until(lambda: fake.requests_to("/api/event"), what="the event request")
    expected = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
    assert fake.requests_to("/api/event")[0]["headers"]["authorization"] == expected
    assert fake.requests_to("/api/session")[0]["headers"]["authorization"] == expected


def test_no_password_sends_no_authorization_header(fake, client_factory):
    client_factory(password=None).create_session("desktop", None, "Voice")
    assert "authorization" not in fake.requests_to("/api/session")[0]["headers"]


@pytest.mark.parametrize("decision", ["always", "allow", "", "ONCE"])
def test_reply_permission_refuses_anything_but_once_or_reject(fake, client_factory, decision):
    with pytest.raises(ValueError):
        client_factory().reply_permission("ses_1", "per_1", decision)
    assert fake.requests_to("/reply") == []


@pytest.mark.parametrize(
    "decision, message, body",
    [
        ("once", None, {"decision": "once"}),
        ("reject", None, {"decision": "reject"}),
        ("reject", "Stopped by the person.", {"decision": "reject", "message": "Stopped by the person."}),
    ],
)
def test_reply_permission_sends_the_decision(fake, client_factory, decision, message, body):
    client_factory().reply_permission("ses_1", "per_1", decision, message)
    (req,) = fake.requests_to("/reply")
    assert (req["method"], req["path"], req["body"]) == ("POST", "/api/session/ses_1/permission/per_1/reply", body)


@pytest.mark.parametrize(
    "spec, model",
    [
        ("prov/model-x", {"providerID": "prov", "id": "model-x"}),
        ("prov/model-x#low", {"providerID": "prov", "id": "model-x", "variant": "low"}),
        ("prov/family/model-x#high", {"providerID": "prov", "id": "family/model-x", "variant": "high"}),
    ],
)
def test_create_session_returns_the_id_and_sends_agent_and_model(fake, client_factory, tmp_path, spec, model):
    sid = client_factory().create_session("desktop", ModelRef.parse(spec), "Voice")
    assert sid == "ses_1"
    (req,) = fake.requests_to("/api/session")
    assert req["body"] == {"title": "Voice", "agent": "desktop", "model": model, "location": {"directory": str(tmp_path)}}


@pytest.mark.parametrize("spec", ["model-x", "/model-x", "prov/", "prov/#low", ""])
def test_a_model_without_provider_and_id_is_refused(spec):
    with pytest.raises(ValueError):
        ModelRef.parse(spec)


@pytest.mark.parametrize("delivery, expected", [(None, None), ("steer", "steer"), ("queue", "queue")])
def test_prompt_sends_text_and_optional_delivery(fake, client_factory, delivery, expected):
    msg_id = client_factory().prompt("ses_1", "open the folder", delivery)
    (req,) = fake.requests_to("/prompt")
    assert req["body"]["text"] == "open the folder"
    assert req["body"]["id"] == msg_id
    assert req["body"].get("delivery") == expected


def test_interrupt_does_not_resume_and_reports_the_result(fake, client_factory):
    assert client_factory().interrupt("ses_1") is True
    (req,) = fake.requests_to("/interrupt")
    assert req["query"] == "resume=false"


def test_inbox_and_permissions_are_listed_and_inbox_items_cancelled(fake, client_factory):
    client = client_factory()
    assert client.inbox("ses_1") == [{"id": "inb_1"}]
    assert client.permissions("ses_1") == [{"id": "per_1", "action": "desktop_confirm"}]
    client.cancel_inbox("ses_1", "inb_1")
    (req,) = [r for r in fake.requests if r["method"] == "DELETE"]
    assert req["path"] == "/api/session/ses_1/inbox/inb_1"


def test_a_server_error_raises(fake, client_factory):
    fake.fail_with = 500
    with pytest.raises(httpx.HTTPStatusError):
        client_factory().prompt("ses_1", "hello")
