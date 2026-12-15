"""Remote recognizers against loopback fakes: a websocket server speaking the realtime
protocol and an HTTP server for the upload endpoint. No network beyond 127.0.0.1."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
import wave
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import numpy as np
import pytest
from websockets.sync.server import serve

from owc_voice.remote_asr import (
    RemoteStreamingRecognizer,
    RemoteUploadRecognizer,
    Resampler16to24,
    encode_wav,
)

CHUNK = np.zeros(1600, dtype=np.float32)  # 100 ms at 16 kHz


def wait_until(cond: Callable[[], object], timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := cond():
            return result
        time.sleep(0.01)
    raise AssertionError("condition not met in time")


# ---- fake HTTP upload server ----------------------------------------------------------


class UploadServer:
    def __init__(self, status: int = 200, reply: dict | None = None) -> None:
        outer = self
        self.requests: list[tuple[str, bytes]] = []
        self.status = status
        self.reply = reply if reply is not None else {"text": "  Hallo Welt. ", "language": "German"}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, body))
                data = json.dumps(outer.reply).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args) -> None:
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def upload_server():
    servers: list[UploadServer] = []

    def make(**kw) -> UploadServer:
        servers.append(UploadServer(**kw))
        return servers[-1]

    yield make
    for s in servers:
        s.stop()


def test_upload_posts_wav_and_language_and_returns_transcript(upload_server):
    srv = upload_server()
    result = RemoteUploadRecognizer(srv.url, language="de").transcribe(np.zeros(16000, dtype=np.float32))
    path, body = srv.requests[0]
    assert path == "/v1/audio/transcriptions"
    assert b'name="file"' in body and b"RIFF" in body
    assert b'name="language"' in body and b"\r\n\r\nde\r\n" in body
    assert (result.text, result.language) == ("Hallo Welt.", "de")


def test_upload_omits_language_when_unset(upload_server):
    srv = upload_server()
    RemoteUploadRecognizer(srv.url).transcribe(np.zeros(1600, dtype=np.float32))
    assert b'name="language"' not in srv.requests[0][1]


def test_upload_sends_prompt_word_list(upload_server):
    srv = upload_server()
    RemoteUploadRecognizer(srv.url, prompt="Rechner, Editor").transcribe(np.zeros(1600, dtype=np.float32))
    assert b'name="prompt"' in srv.requests[0][1] and b"Rechner, Editor" in srv.requests[0][1]


def test_upload_http_error_raises(upload_server):
    srv = upload_server(status=500, reply={"error": "boom"})
    with pytest.raises(httpx.HTTPStatusError):
        RemoteUploadRecognizer(srv.url).transcribe(np.zeros(1600, dtype=np.float32))


def test_upload_unreachable_server_raises_quickly():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(httpx.TransportError):
        RemoteUploadRecognizer(f"http://127.0.0.1:{port}", timeout=2).transcribe(np.zeros(1600, dtype=np.float32))


def test_encode_wav_is_16khz_mono_16bit():
    with wave.open(io.BytesIO(encode_wav(np.zeros(1600, dtype=np.float32)))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (16000, 1, 2, 1600)


# ---- resampler ------------------------------------------------------------------------


def test_resampler_makes_three_halves_as_many_samples():
    out = Resampler16to24().process(np.zeros(16000, dtype=np.float32))
    assert abs(len(out) - 24000) <= 1


def test_resampler_chunked_equals_one_shot():
    x = np.sin(np.linspace(0, 200, 16000)).astype(np.float32)
    whole = Resampler16to24().process(x)
    r = Resampler16to24()
    chunked = np.concatenate([r.process(x[i : i + 512]) for i in range(0, len(x), 512)])
    assert len(chunked) == len(whole)
    assert np.allclose(chunked, whole, atol=1e-6)


# ---- fake websocket server ------------------------------------------------------------


class WsServer:
    """Runs `handler(ws, log)` for each connection; `log` collects what the client sent."""

    def __init__(self, handler: Callable) -> None:
        self.connections: list[list] = []

        def run(ws) -> None:
            log: list = []
            self.connections.append(log)
            handler(ws, log)

        self._server = serve(run, "127.0.0.1", 0, compression=None)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"ws://127.0.0.1:{self._server.socket.getsockname()[1]}/"

    def stop(self) -> None:
        self._server.shutdown()
        self._thread.join(2)


@pytest.fixture
def ws_server():
    servers: list[WsServer] = []

    def make(handler: Callable) -> WsServer:
        servers.append(WsServer(handler))
        return servers[-1]

    yield make
    for s in servers:
        s.stop()


@pytest.fixture
def recognizers():
    made: list[RemoteStreamingRecognizer] = []

    def make(*a, **kw) -> RemoteStreamingRecognizer:
        made.append(RemoteStreamingRecognizer(*a, **kw))
        return made[-1]

    yield make
    for r in made:
        r.close()


def record(ws, log: list, on_binary: Callable | None = None) -> None:
    """Default handler loop: log every message, hand binary frames to `on_binary`."""
    try:
        for m in ws:
            log.append(m)
            if isinstance(m, bytes) and on_binary:
                on_binary(ws, sum(len(x) for x in log if isinstance(x, bytes)))
            if isinstance(m, str) and json.loads(m).get("type") == "endStream":
                return
    except Exception:  # noqa: BLE001 - client went away
        pass


def test_streaming_opens_with_config_then_phrases_then_pcm(ws_server, recognizers):
    srv = ws_server(lambda ws, log: record(ws, log))
    rec = recognizers(srv.url, phrases=["Rechner"])
    rec.accept(CHUNK)
    log = wait_until(lambda: len(srv.connections) and len(srv.connections[0]) >= 3 and srv.connections[0])
    assert json.loads(log[0]) == {"audioEncoding": "PCM_24KHZ", "mode": "ENDPOINTING"}
    assert json.loads(log[1]) == {"type": "phrases", "phrases": ["Rechner"]}
    assert isinstance(log[2], bytes)


def test_streaming_sends_24khz_pcm(ws_server, recognizers):
    srv = ws_server(lambda ws, log: record(ws, log))
    rec = recognizers(srv.url)
    for _ in range(10):  # one second of audio
        rec.accept(CHUNK)
    def received() -> int:
        return sum(len(m) for m in srv.connections[0] if isinstance(m, bytes)) if srv.connections else 0

    wait_until(lambda: received() >= 47_990)
    assert abs(received() - 48_000) <= 4  # 24000 samples x 2 bytes


def test_streaming_partial_has_stable_common_prefix(ws_server, recognizers):
    def handler(ws, log):
        def on_binary(ws, total):
            if total > 0 and not log_state:
                log_state.append(1)
                ws.send(json.dumps({"type": "transcript", "transcript": "Navigate to.", "final": False}))
                time.sleep(0.15)
                ws.send(json.dumps({"type": "transcript", "transcript": "Navigate to my downloads.", "final": False}))

        record(ws, log, on_binary)

    log_state: list[int] = []
    srv = ws_server(handler)
    rec = recognizers(srv.url, language="en")
    seen = []

    def poll():
        p = rec.accept(CHUNK)
        if p:
            seen.append(p)
        return len(seen) >= 2 and seen

    wait_until(poll)
    assert seen[0].text == "Navigate to."
    assert (seen[1].text, seen[1].stable, seen[1].language) == ("Navigate to my downloads.", "Navigate to", "en")


def test_streaming_unchanged_interim_yields_no_new_partial(ws_server, recognizers):
    def handler(ws, log):
        record(ws, log, lambda ws, total: ws.send(json.dumps({"type": "transcript", "transcript": "Hallo", "final": False})))

    srv = ws_server(handler)
    rec = recognizers(srv.url)
    wait_until(lambda: rec.accept(CHUNK))
    time.sleep(0.2)
    assert [rec.accept(CHUNK) for _ in range(5)] == [None] * 5


def test_streaming_any_partial_exposes_current_text(ws_server, recognizers):
    def handler(ws, log):
        record(ws, log, lambda ws, total: ws.send(json.dumps({"type": "transcript", "transcript": "Stopp", "final": False})))

    rec = recognizers(ws_server(handler).url, language="de")
    wait_until(lambda: rec.accept(CHUNK))
    assert rec.any_partial() == {"de": "Stopp"}


def complete(turn: str, text: str, confs: list[float]) -> str:
    words = [{"word": w, "confidence": c} for w, c in zip(text.split(), confs)]
    return json.dumps({"type": "speechComplete", "turnId": turn, "transcript": text, "words": words})


def test_final_flushes_with_endstream_and_averages_confidence(ws_server, recognizers):
    def handler(ws, log):
        for m in ws:
            log.append(m)
            if isinstance(m, str) and json.loads(m).get("type") == "endStream":
                ws.send(complete("1", "Stopp jetzt", [1.0, 0.5]))
                return

    srv = ws_server(handler)
    rec = recognizers(srv.url, language="de")
    rec.accept(CHUNK)
    fast = rec.final()
    assert (fast.text, fast.language, fast.confidence) == ("Stopp jetzt", "de", 0.75)
    assert json.loads(srv.connections[0][-1]) == {"type": "endStream"}


def test_final_joins_turns_the_server_split_on_its_own(ws_server, recognizers):
    def handler(ws, log):
        sent = []

        def on_binary(ws, total):
            if not sent:
                sent.append(1)
                ws.send(complete("1", "Öffne den Rechner", [1.0, 1.0, 1.0]))
                ws.send(json.dumps({"type": "transcript", "transcript": "Sag mir", "final": False}))

        for m in ws:
            log.append(m)
            if isinstance(m, bytes):
                on_binary(ws, 0)
            elif json.loads(m).get("type") == "endStream":
                ws.send(complete("2", "Sag mir das Ergebnis", [1.0] * 4))
                return

    rec = recognizers(ws_server(handler).url)
    wait_until(lambda: rec.accept(CHUNK) and rec.any_partial()["remote"].startswith("Öffne den Rechner Sag"))
    assert rec.final().text == "Öffne den Rechner Sag mir das Ergebnis"


def test_an_unfinished_interim_is_not_a_final_after_timeout(ws_server, recognizers):
    def handler(ws, log):
        record(ws, log, lambda ws, total: ws.send(json.dumps({"type": "transcript", "transcript": "Hallo Wel", "final": False})))
        time.sleep(1)  # keeps the socket open after endStream without answering

    rec = recognizers(ws_server(handler).url)
    rec.final_timeout = 0.3
    wait_until(lambda: rec.accept(CHUNK))
    t0 = time.monotonic()
    fast = rec.final()
    assert 0.25 <= time.monotonic() - t0 < 0.9
    # Partial speech must not become a request: empty lets the local recognizer decide.
    assert (fast.text, fast.confidence) == ("", 0.0)


def test_server_closing_after_final_turn_is_not_an_error(ws_server, recognizers):
    def handler(ws, log):
        for m in ws:
            if isinstance(m, str) and json.loads(m).get("type") == "endStream":
                ws.send(complete("1", "Hallo", [1.0]))
                ws.close()
                return

    rec = recognizers(ws_server(handler).url)
    rec.accept(CHUNK)
    assert rec.final().text == "Hallo"
    assert rec.error is None


def test_unreachable_server_never_blocks_accept_and_final_is_empty(recognizers):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rec = recognizers(f"ws://127.0.0.1:{port}/", language="de")
    t0 = time.monotonic()
    results = [rec.accept(CHUNK) for _ in range(20)]
    assert time.monotonic() - t0 < 0.1
    assert results == [None] * 20
    fast = rec.final()
    assert (fast.text, fast.confidence) == ("", 0.0)
    assert wait_until(lambda: rec.error, timeout=6)  # a refused connect takes ~2 s on Windows


def test_reset_opens_a_new_connection_for_the_next_utterance(ws_server, recognizers):
    srv = ws_server(lambda ws, log: record(ws, log))
    rec = recognizers(srv.url)
    rec.accept(CHUNK)
    wait_until(lambda: len(srv.connections) == 1)
    rec.reset()
    rec.accept(CHUNK)
    wait_until(lambda: len(srv.connections) == 2 and len(srv.connections[1]) >= 2)


def test_reset_forgets_the_previous_utterance_text(ws_server, recognizers):
    def handler(ws, log):
        record(ws, log, lambda ws, total: ws.send(json.dumps({"type": "transcript", "transcript": "Alt", "final": False})))

    rec = recognizers(ws_server(handler).url)
    wait_until(lambda: rec.accept(CHUNK))
    rec.reset()
    assert rec.any_partial() == {"remote": ""}


def test_first_interim_time_is_recorded(ws_server, recognizers):
    def handler(ws, log):
        record(ws, log, lambda ws, total: ws.send(json.dumps({"type": "transcript", "transcript": "Hi", "final": False})))

    rec = recognizers(ws_server(handler).url)
    assert rec.first_interim_at is None
    t0 = time.monotonic()
    wait_until(lambda: rec.accept(CHUNK))
    assert t0 <= rec.first_interim_at <= time.monotonic()
