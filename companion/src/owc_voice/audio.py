"""Audio input: the microphone (sounddevice) or WAV files (test input), resampled to
16 kHz mono and cut into utterances by the VAD endpointer.

The sounddevice callback only copies samples into a bounded queue; VAD runs on the
listener thread. The microphone stream exists only while listening: muting or turning
listening off closes the device.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .vad import FRAME, FRAME_SECONDS, SAMPLE_RATE, Endpointer, EndpointConfig, SileroVad, Utterance

log = logging.getLogger(__name__)


def to_mono_16k(samples: np.ndarray, rate: int) -> np.ndarray:
    """Mix to mono and resample linearly to 16 kHz (enough for speech recognition)."""
    x = samples.astype(np.float32, copy=False)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if rate == SAMPLE_RATE or len(x) == 0:
        return x
    n = int(round(len(x) * SAMPLE_RATE / rate))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def read_wav(path: Path) -> np.ndarray:
    """A 16-bit PCM WAV file as mono float32 at 16 kHz."""
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{path}: only 16-bit PCM WAV is supported")
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
        channels, rate = w.getnchannels(), w.getframerate()
    if channels > 1:
        raw = raw.reshape(-1, channels)
    return to_mono_16k(raw, rate)


class SilenceWatch:
    """Says when an open microphone delivers (near) digital silence: a muted or blocked
    input. Any working microphone hears its own noise floor well above the threshold;
    a hardware-muted array, for example, delivers about -90 dBFS and Windows' privacy
    block delivers exact zeros (-120 here)."""

    def __init__(self, threshold_dbfs: float = -80.0, seconds: float = 2.0, gap_s: float = 0.5) -> None:
        self.threshold_dbfs = threshold_dbfs
        self.seconds = seconds
        self.gap_s = gap_s  # levels further apart than this: the microphone was closed between
        self._quiet_since: float | None = None
        self._last: float | None = None

    def observe(self, level_dbfs: float, now: float) -> bool:
        if self._last is not None and now - self._last > self.gap_s:
            self._quiet_since = None
        self._last = now
        if level_dbfs >= self.threshold_dbfs:
            self._quiet_since = None
            return False
        if self._quiet_since is None:
            self._quiet_since = now
        return now - self._quiet_since >= self.seconds


def rms_dbfs(x: np.ndarray) -> float:
    if len(x) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20 * np.log10(max(rms, 1e-6))


@dataclass
class HeardUtterance:
    utterance: Utterance
    speech_end_time: float  # time.monotonic() when the last voiced sample was captured
    endpoint_time: float  # time.monotonic() when the endpoint was decided
    generation: int  # listening generation it was captured in; stale ones are dropped


class Listener:
    """Runs VAD over whatever audio is fed in and reports utterances.

    Feed audio with `feed(samples)` (16 kHz mono float32) from any thread. Callbacks run
    on the listener thread: `on_utterance(HeardUtterance)`, `on_speaking(bool)`,
    `on_level(dbfs)`.
    """

    def __init__(
        self,
        on_utterance: Callable[[HeardUtterance], None],
        on_speaking: Callable[[bool], None] = lambda s: None,
        on_level: Callable[[float], None] = lambda d: None,
        config: EndpointConfig | None = None,
        on_voice: Callable[[np.ndarray, bool], None] = lambda samples, started: None,
    ) -> None:
        # on_voice(samples, started): audio of the utterance in progress, as it arrives;
        # `started` marks the first call of an utterance (it carries the pre-roll).
        self._on_voice = on_voice
        self._vad = SileroVad()
        self._endpointer = Endpointer(config or EndpointConfig())
        self._queue: queue.Queue[tuple[int, np.ndarray, float] | None] = queue.Queue(maxsize=400)
        self._pending = np.zeros(0, dtype=np.float32)
        self._on_utterance = on_utterance
        self._on_speaking = on_speaking
        self._on_level = on_level
        self.generation = 0
        self._was_speaking = False
        self._thread = threading.Thread(target=self._run, name="owc-vad", daemon=True)
        self._thread.start()
        self.dropped_blocks = 0
        self.lag_s = 0.0
        self.max_lag_s = 0.0

    def new_generation(self) -> None:
        """Forget audio and any utterance in progress (on mute, off and stop)."""
        self.generation += 1

    def feed(self, samples: np.ndarray, captured_at: float | None = None) -> None:
        try:
            self._queue.put_nowait((self.generation, samples, captured_at or time.monotonic()))
        except queue.Full:
            self.dropped_blocks += 1

    def close(self) -> None:
        self._queue.put(None)

    def _run(self) -> None:
        current = self.generation
        frame_index_time: dict[int, float] = {}
        index = 0
        last_level = 0.0
        while (item := self._queue.get()) is not None:
            gen, samples, captured_at = item
            if gen != current:
                current = gen
                self._endpointer.reset()
                self._vad.reset()
                self._pending = np.zeros(0, dtype=np.float32)
                frame_index_time.clear()
                index = 0
                self._set_speaking(False)
            if gen != self.generation:
                continue  # captured before a mute/off/stop
            self.lag_s = time.monotonic() - captured_at  # how far analysis runs behind capture
            self.max_lag_s = max(self.max_lag_s, self.lag_s)
            buf = np.concatenate([self._pending, samples])
            n = len(buf) // FRAME
            # `captured_at` is when the last sample of `samples` (and of `buf`) was captured.
            buf_start = captured_at - len(buf) / SAMPLE_RATE
            for k in range(n):
                frame = buf[k * FRAME : (k + 1) * FRAME]
                frame_end_time = buf_start + (k + 1) * FRAME_SECONDS
                frame_index_time[index] = frame_end_time
                prob = self._vad(frame)
                was = self._endpointer.speaking
                utt = self._endpointer.push(frame, prob)
                index += 1
                if not was and self._endpointer.speaking:
                    self._on_voice(self._endpointer.frames_so_far(), True)
                elif was:
                    self._on_voice(frame, False)
                if utt is not None:
                    end_t = frame_index_time.get(utt.speech_end_frame - 1, frame_end_time)
                    heard = HeardUtterance(utt, speech_end_time=end_t, endpoint_time=time.monotonic(), generation=gen)
                    frame_index_time = {i: t for i, t in frame_index_time.items() if i >= index - 64}
                    self._on_utterance(heard)
                # After the utterance: speech that ends without one (too short) was dropped.
                self._set_speaking(self._endpointer.speaking)
                if len(frame_index_time) > 4096:
                    frame_index_time = {i: t for i, t in frame_index_time.items() if i >= index - 2048}
            self._pending = buf[n * FRAME :]
            now = time.monotonic()
            if now - last_level > 0.1:
                last_level = now
                self._on_level(rms_dbfs(samples))

    def _set_speaking(self, speaking: bool) -> None:
        if speaking != self._was_speaking:
            self._was_speaking = speaking
            self._on_speaking(speaking)


class Microphone:
    """The default (or a named) input device, open only between `open()` and `close()`."""

    def __init__(self, listener: Listener, device: str | int | None = None) -> None:
        self._listener = listener
        self._device = device
        self._stream = None
        self._rate = SAMPLE_RATE
        self.opened_count = 0

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def open(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd

        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=FRAME, device=self._device,
                callback=self._callback,
            )
            self._rate = SAMPLE_RATE
        except Exception:
            # Some devices only offer their native rate; resample ourselves.
            info = sd.query_devices(self._device, "input")
            self._rate = int(info["default_samplerate"])
            stream = sd.InputStream(
                samplerate=self._rate, channels=1, dtype="float32", device=self._device, callback=self._callback
            )
        stream.start()
        self._stream = stream
        self.opened_count += 1
        log.info("microphone open (%s Hz)", self._rate)

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()
            stream.close()
            log.info("microphone closed")

    def _callback(self, indata, frames, time_info, status) -> None:  # sounddevice thread
        self._listener.feed(to_mono_16k(indata.copy(), self._rate))


class WavFeeder:
    """Test input: plays WAV files into the listener at real-time pace (no speakers)."""

    def __init__(self, listener: Listener, block_s: float = 0.032) -> None:
        self._listener = listener
        self._block = int(SAMPLE_RATE * block_s)

    def play(self, samples: np.ndarray, lead_silence_s: float = 0.3, tail_silence_s: float = 1.5) -> None:
        silence = lambda s: np.zeros(int(SAMPLE_RATE * s), dtype=np.float32)  # noqa: E731
        audio = np.concatenate([silence(lead_silence_s), samples, silence(tail_silence_s)])
        t0 = time.monotonic()
        for k in range(0, len(audio), self._block):
            block = audio[k : k + self._block]
            due = t0 + (k + len(block)) / SAMPLE_RATE
            delay = due - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._listener.feed(block, captured_at=due)
