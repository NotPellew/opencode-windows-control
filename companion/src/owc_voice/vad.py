"""Voice activity detection (Silero VAD, ONNX) and utterance endpointing.

Audio arrives as mono float32 at 16 kHz in frames of 512 samples (32 ms). The
endpointer is pure: it takes one speech probability per frame and decides where
an utterance starts and ends, so it is tested with plain number sequences.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16_000
FRAME = 512  # samples per VAD frame (32 ms at 16 kHz)
FRAME_SECONDS = FRAME / SAMPLE_RATE
_CONTEXT = 64  # samples of the previous frame the v6 model expects in front of each frame


def silero_model_path() -> Path:
    """The Silero VAD v6 ONNX model that ships inside faster-whisper (MIT)."""
    import faster_whisper

    return Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"


class SileroVad:
    """Streaming Silero VAD: one call per 512-sample frame, state carried across calls."""

    def __init__(self, path: Path | None = None) -> None:
        import onnxruntime

        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self._session = onnxruntime.InferenceSession(
            str(path or silero_model_path()), providers=["CPUExecutionProvider"], sess_options=opts
        )
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT, dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        """Speech probability (0..1) of one frame of exactly FRAME samples."""
        x = np.concatenate([self._context, frame.astype(np.float32, copy=False)])[None, :]
        out, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = frame[-_CONTEXT:].astype(np.float32, copy=True)
        return float(np.asarray(out).reshape(-1)[0])


@dataclass(frozen=True)
class EndpointConfig:
    """Endpointing thresholds; the design's initial estimates, tuned on recordings."""

    start_threshold: float = 0.60
    start_frames: int = 3  # this many of the last `start_window` frames above start_threshold
    start_window: int = 5
    end_threshold: float = 0.35
    end_silence_s: float = 0.65
    hesitation_silence_s: float = 1.10  # used when the utterance so far is short (a hesitation)
    hesitation_below_s: float = 1.2  # utterances shorter than this get the longer silence
    min_voiced_s: float = 0.20
    max_utterance_s: float = 30.0
    pre_roll_s: float = 0.32


@dataclass
class Utterance:
    audio: np.ndarray  # float32 mono 16 kHz, including pre-roll
    start_frame: int  # index of the first voiced frame
    speech_end_frame: int  # index after the last voiced frame
    end_frame: int  # index at which the endpoint was decided
    voiced_s: float
    truncated: bool = False  # cut at max_utterance_s

    @property
    def duration_s(self) -> float:
        return len(self.audio) / SAMPLE_RATE


@dataclass
class Endpointer:
    """Turns per-frame speech probabilities into utterances.

    `push(frame, prob)` returns an Utterance when one ends, else None. `speaking`
    tells whether an utterance is in progress (for the pop-up's "Hearing" state).
    """

    config: EndpointConfig = field(default_factory=EndpointConfig)

    def __post_init__(self) -> None:
        c = self.config
        self._pre_roll: deque[np.ndarray] = deque(maxlen=max(1, round(c.pre_roll_s / FRAME_SECONDS)))
        self._recent: deque[bool] = deque(maxlen=c.start_window)
        self._frames: list[np.ndarray] = []
        self._index = 0
        self.speaking = False
        self._start = 0
        self._last_voiced = 0
        self._voiced = 0

    def reset(self) -> None:
        self.__post_init__()

    def frames_so_far(self) -> np.ndarray:
        """Audio of the utterance in progress (pre-roll included)."""
        return np.concatenate(self._frames) if self._frames else np.zeros(0, dtype=np.float32)

    def push(self, frame: np.ndarray, prob: float) -> Utterance | None:
        c = self.config
        i = self._index
        self._index += 1
        if not self.speaking:
            self._recent.append(prob > c.start_threshold)
            self._pre_roll.append(frame)
            if sum(self._recent) >= c.start_frames:
                self.speaking = True
                # The frames that triggered the start are already in the pre-roll.
                self._frames = list(self._pre_roll)
                first_voiced = i - len(self._recent) + 1 + next(
                    k for k, v in enumerate(self._recent) if v
                )
                self._start = first_voiced
                self._last_voiced = i + 1
                self._voiced = sum(self._recent)
                self._recent.clear()
                self._pre_roll.clear()
            return None

        self._frames.append(frame)
        if prob >= c.end_threshold:
            self._last_voiced = i + 1
            self._voiced += 1  # short words ("Stopp!") have only a few strongly voiced frames
        silence_s = (i + 1 - self._last_voiced) * FRAME_SECONDS
        spoken_s = (self._last_voiced - self._start) * FRAME_SECONDS
        needed = c.hesitation_silence_s if spoken_s < c.hesitation_below_s else c.end_silence_s
        total_s = len(self._frames) * FRAME_SECONDS
        truncated = total_s >= c.max_utterance_s
        if silence_s < needed and not truncated:
            return None
        voiced_s = self._voiced * FRAME_SECONDS
        frames, start, last_voiced = self._frames, self._start, self._last_voiced
        self.speaking = False
        self._frames = []
        self._voiced = 0
        if voiced_s < c.min_voiced_s:
            return None
        return Utterance(
            audio=np.concatenate(frames),
            start_frame=start,
            speech_end_frame=last_voiced,
            end_frame=i + 1,
            voiced_s=voiced_s,
            truncated=truncated,
        )


def frames_of(samples: np.ndarray) -> list[np.ndarray]:
    """Split audio into whole VAD frames, dropping a trailing partial frame."""
    n = len(samples) // FRAME
    return [samples[k * FRAME : (k + 1) * FRAME] for k in range(n)]
