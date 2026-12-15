"""Remote speech recognition against a home ASR server (Qwen3-ASR behind an
OpenAI-compatible upload endpoint plus a streaming websocket).

The server addresses come from settings or arguments only; nothing is hard-coded here.
Audio leaves the machine, so this is opt-in like `speech.RemoteTranscriber`; there is no
silent fallback to a local recognizer.

Streaming wire format ("Thalvi realtime protocol", observed against the server):

    client -> {"audioEncoding": "PCM_24KHZ", "mode": "ENDPOINTING"}      (text, once)
    client -> {"type": "phrases", "phrases": [...]}                      (text, optional)
    client -> raw 24 kHz mono s16le PCM                                  (binary, ~100 ms)
    client -> {"type": "endStream"}                                      (text, flush)
    server -> {"sessionId": ..., "phraseBoosting": true}                 (hello)
    server -> {"type": "transcript", "transcript": str, "final": false}  (interim)
    server -> {"type": "speechComplete", "turnId": str, "transcript": str,
               "words": [{"word": str, "confidence": float}, ...]}       (one per turn)

A long utterance is split into several turns by the server's own endpointing, so the
text is the turns joined plus the interim of the turn in progress. After `endStream` the
server flushes the open turn and then closes the socket without a close frame; that is
a normal end, not an error.
"""

from __future__ import annotations

import io
import json
import logging
import queue
import threading
import time
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from .speech import Transcript
from .streaming import FastFinal, Partial, common_prefix_words
from .vad import SAMPLE_RATE

log = logging.getLogger(__name__)

WS_RATE = 24_000
_LANGUAGE_CODES = {"german": "de", "english": "en"}
_TRAILING_PUNCT = ".,;:!?"


def encode_wav(audio: np.ndarray, rate: int = SAMPLE_RATE) -> bytes:
    """16-bit mono WAV bytes from float32 samples in [-1, 1]."""
    body = io.BytesIO()
    with wave.open(body, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return body.getvalue()


class RemoteUploadRecognizer:
    """`POST {base}/v1/audio/transcriptions` with the whole utterance as a WAV."""

    def __init__(
        self, base_url: str, language: str | None = None, timeout: float = 10, prompt: str | None = None
    ) -> None:
        import httpx

        self._client = httpx.Client(timeout=timeout)
        self._url = base_url.rstrip("/") + "/v1/audio/transcriptions"
        self.language = language or None
        self.prompt = prompt or None

    def transcribe(self, audio: np.ndarray) -> Transcript:
        t0 = time.perf_counter()
        data: dict[str, str] = {}
        if self.language:
            data["language"] = self.language
        if self.prompt:
            data["prompt"] = self.prompt
        r = self._client.post(
            self._url, data=data, files={"file": ("speech.wav", encode_wav(audio), "audio/wav")}
        )
        r.raise_for_status()
        payload = r.json()
        spoken = str(payload.get("language") or self.language or "")
        return Transcript(
            text=str(payload.get("text", "")).strip(),
            language=_LANGUAGE_CODES.get(spoken.lower(), spoken),
            seconds=time.perf_counter() - t0,
        )

    def close(self) -> None:
        self._client.close()


class Resampler16to24:
    """Streaming 16 kHz -> 24 kHz linear interpolation that stays continuous across chunks."""

    _STEP = SAMPLE_RATE / WS_RATE

    def __init__(self) -> None:
        self._carry = np.zeros(0, dtype=np.float32)
        self._pos = 0.0  # next output position, in samples relative to the start of _carry

    def process(self, samples: np.ndarray) -> np.ndarray:
        buf = np.concatenate([self._carry, np.asarray(samples, dtype=np.float32)])
        if len(buf) == 0:
            return np.zeros(0, dtype=np.float32)
        last = len(buf) - 1
        count = int((last - self._pos) // self._STEP) + 1 if self._pos <= last else 0
        positions = self._pos + self._STEP * np.arange(count)
        out = np.interp(positions, np.arange(len(buf)), buf).astype(np.float32)
        next_pos = self._pos + self._STEP * count
        keep = min(int(next_pos), last)
        self._carry = buf[keep:]
        self._pos = next_pos - keep
        return out


@dataclass
class _State:
    """What the receiver thread learned; guarded by `cond`."""

    cond: threading.Condition = field(default_factory=threading.Condition)
    turns: list[str] = field(default_factory=list)
    confidences: list[float] = field(default_factory=list)
    interim: str = ""
    flushed_turns: int = 0  # speechComplete count when endStream was queued
    ended: bool = False  # the connection is over (clean close, server close or error)
    error: str | None = None
    first_interim_at: float | None = None
    events: list[dict] = field(default_factory=list)  # a short log of what arrived, for diagnosis

    def text(self) -> str:
        return " ".join(t for t in [*self.turns, self.interim] if t).strip()


class _Session:
    """One websocket connection = one utterance. Connecting happens on a worker thread,
    so `send_audio` only ever puts bytes on a queue."""

    def __init__(self, url: str, phrases: Sequence[str], connect_timeout: float) -> None:
        self.state = _State()
        self._url = url
        self._phrases = list(phrases)
        self._connect_timeout = connect_timeout
        self._out: queue.Queue[bytes | str | None] = queue.Queue()
        self._closing = threading.Event()
        self._ws = None
        self._thread = threading.Thread(target=self._run, name="remote-asr", daemon=True)
        self._thread.start()

    def send_audio(self, pcm: bytes) -> None:
        self._out.put(pcm)

    def end_stream(self) -> None:
        with self.state.cond:
            self.state.flushed_turns = len(self.state.turns)
        self._out.put(json.dumps({"type": "endStream"}))

    def close(self) -> None:
        self._closing.set()
        self._out.put(None)
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _finish(self, error: str | None = None, *, always: bool = False) -> None:
        """Mark the connection over. An error is kept unless it is just our own close()."""
        with self.state.cond:
            self.state.ended = True
            if error and (always or not self._closing.is_set()):
                self.state.error = error
            self.state.cond.notify_all()

    def _run(self) -> None:
        from websockets.sync.client import connect

        try:
            with connect(self._url, open_timeout=self._connect_timeout, compression=None, max_size=None) as ws:
                self._ws = ws
                if self._closing.is_set():
                    return
                threading.Thread(target=self._send_loop, args=(ws,), name="remote-asr-send", daemon=True).start()
                try:
                    for message in ws:
                        if isinstance(message, str):
                            self._on_message(message)
                except Exception as e:  # noqa: BLE001 - the server closes without a close frame after endStream
                    log.debug("remote asr receive ended: %r", e)
        except Exception as e:  # noqa: BLE001 - refused, unreachable, timeout, bad handshake
            self._finish(f"{type(e).__name__}: {e}", always=True)
            return
        self._finish()

    def _send_loop(self, ws) -> None:
        try:
            ws.send(json.dumps({"audioEncoding": "PCM_24KHZ", "mode": "ENDPOINTING"}))
            if self._phrases:
                ws.send(json.dumps({"type": "phrases", "phrases": self._phrases}))
            while (item := self._out.get()) is not None:
                ws.send(item)
        except Exception as e:  # noqa: BLE001
            log.debug("remote asr send ended: %r", e)
            self._finish(f"{type(e).__name__}: {e}")

    def _on_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        kind = msg.get("type")
        with self.state.cond:
            if len(self.state.events) < 200:
                self.state.events.append(msg)
            if kind == "transcript":
                if self.state.first_interim_at is None and msg.get("transcript"):
                    self.state.first_interim_at = time.monotonic()
                self.state.interim = str(msg.get("transcript", "")).strip()
            elif kind == "speechComplete":
                text = str(msg.get("transcript", "")).strip()
                if text:
                    self.state.turns.append(text)
                self.state.confidences.extend(float(w.get("confidence", 0.0)) for w in msg.get("words") or [])
                self.state.interim = ""
            self.state.cond.notify_all()


def _strip_end(text: str) -> str:
    return text.rstrip(_TRAILING_PUNCT + " ")


class RemoteStreamingRecognizer:
    """Same calls as `streaming.StreamingRecognizer`, backed by the home ASR websocket.

    `reset()` starts a new utterance on a fresh connection (the connect runs in the
    background and audio queues behind it), `accept()` never blocks, `final()` flushes
    and waits at most `final_timeout` seconds. If the server cannot be reached,
    `accept()` yields nothing and `final()` returns an empty result with confidence 0;
    `error` says why, so the caller can fall back or tell the person.
    """

    final_timeout = 2.0

    def __init__(
        self,
        ws_url: str,
        language: str | None = None,
        phrases: Sequence[str] = (),
        connect_timeout: float = 5.0,
    ) -> None:
        self.url = ws_url
        # The protocol has no language selector; kept for the result's language label.
        self.language = language or None
        self._phrases = list(phrases)
        self._connect_timeout = connect_timeout
        self._session: _Session | None = None
        self._resampler = Resampler16to24()
        self._prev_text = ""
        self.reset()

    # -- StreamingRecognizer API -------------------------------------------------

    def reset(self) -> None:
        if self._session is not None:
            self._session.close()
        self._resampler = Resampler16to24()
        self._prev_text = ""
        self._session = _Session(self.url, self._phrases, self._connect_timeout)

    def accept(self, samples: np.ndarray) -> Partial | None:
        """Queue audio; returns a Partial when the interim transcript changed."""
        session = self._require_session()
        out = self._resampler.process(samples)
        if len(out):
            session.send_audio((np.clip(out, -1, 1) * 32767).astype("<i2").tobytes())
        with session.state.cond:
            text = session.state.text()
        if not text or text == self._prev_text:
            return None
        stable = common_prefix_words(_strip_end(self._prev_text), _strip_end(text))
        self._prev_text = text
        return Partial(text=text, language=self._label(), stable=stable)

    def any_partial(self) -> dict[str, str]:
        state = self._require_session().state
        with state.cond:
            return {self._label(): state.text()}

    def final(self) -> FastFinal:
        session = self._require_session()
        state = session.state
        session.end_stream()
        deadline = time.monotonic() + self.final_timeout
        with state.cond:
            while not state.ended and len(state.turns) <= state.flushed_turns:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                state.cond.wait(left)
            # Only finished turns count: an interim left over (timeout, error, close) is
            # partial speech and must not become a request. Empty lets the caller fall back.
            complete = not state.error and not state.interim and bool(state.turns)
            text = state.text() if complete else ""
            conf = float(np.mean(state.confidences)) if state.confidences and complete else 0.0
        session.close()
        return FastFinal(text=text, language=self._label(), confidence=conf)

    # -- diagnostics ---------------------------------------------------------------

    @property
    def error(self) -> str | None:
        return self._require_session().state.error

    @property
    def first_interim_at(self) -> float | None:
        """`time.monotonic()` when the first non-empty interim arrived, if one did."""
        return self._require_session().state.first_interim_at

    @property
    def events(self) -> list[dict]:
        state = self._require_session().state
        with state.cond:
            return list(state.events)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()

    # -- internals -------------------------------------------------------------------

    def _label(self) -> str:
        return self.language or "remote"

    def _require_session(self) -> _Session:
        assert self._session is not None  # set by reset() in __init__
        return self._session
