"""Speech recognition: local faster-whisper by default, a remote OpenAI-compatible
endpoint only when the person opts in. There is no silent fallback between them."""

from __future__ import annotations

import io
import logging
import os
import time
import wave
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from .vad import SAMPLE_RATE

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    seconds: float  # time spent recognizing


class Recognizer(Protocol):
    def transcribe(self, audio: np.ndarray) -> Transcript: ...


class LocalWhisper:
    """faster-whisper on the CPU with INT8 weights, loaded once at start."""

    def __init__(self, model: str = "small", language: str | None = None, threads: int = 0) -> None:
        from faster_whisper import WhisperModel

        self.language = language or None
        if threads <= 0:
            threads = max(2, min(6, (os.cpu_count() or 4) - 2))
        t0 = time.perf_counter()
        self._model = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
        log.info("whisper %s loaded in %.1f s (%d threads)", model, time.perf_counter() - t0, threads)
        # The first call pays for lazy allocations; pay it now, not on the first command.
        self.transcribe(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))

    def transcribe(self, audio: np.ndarray) -> Transcript:
        t0 = time.perf_counter()
        segments, info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,  # the endpointer already cut the utterance
            without_timestamps=True,
        )
        kept = [s.text for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        text = " ".join(t.strip() for t in kept).strip()
        return Transcript(text=text, language=info.language, seconds=time.perf_counter() - t0)


class RemoteTranscriber:
    """OpenAI-compatible `/v1/audio/transcriptions` (opt-in; audio leaves the machine)."""

    def __init__(self, url: str, api_key: str | None, model: str, language: str | None = None) -> None:
        import httpx

        self._client = httpx.Client(timeout=30)
        self._url = url.rstrip("/") + "/audio/transcriptions" if not url.endswith("/transcriptions") else url
        self._key = api_key
        self._model = model
        self.language = language or None

    def transcribe(self, audio: np.ndarray) -> Transcript:
        t0 = time.perf_counter()
        body = io.BytesIO()
        with wave.open(body, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        data = {"model": self._model}
        if self.language:
            data["language"] = self.language
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        r = self._client.post(
            self._url, data=data, files={"file": ("speech.wav", body.getvalue(), "audio/wav")}, headers=headers
        )
        r.raise_for_status()
        payload = r.json()
        return Transcript(
            text=str(payload.get("text", "")).strip(),
            language=str(payload.get("language", self.language or "")),
            seconds=time.perf_counter() - t0,
        )
