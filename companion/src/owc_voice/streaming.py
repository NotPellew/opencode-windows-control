"""Streaming recognition with Vosk: live partial transcripts while the person is still
speaking, the stop words, and a fast final transcript.

On this class of laptop CPU (4 cores, 15 W) faster-whisper `small` needs about 8 s per
utterance and even `tiny` about 1.2 s, so Whisper cannot produce live partials. Vosk
decodes faster than real time and emits words as they are spoken. One recognizer per
language runs side by side; the language whose words come with the higher confidence
wins. Whisper still produces the final text when Vosk is not confident.

Models (Apache-2.0, alphacephei.com) are downloaded on first run, checked against pinned
SHA-256 sums, and kept in the companion's data folder (~90 MB for German + English).
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import shutil
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

MODELS = {
    "de": ("vosk-model-small-de-0.15", "b7e53c90b1f0a38456f4cd62b366ecd58803cd97cd42b06438e2c131713d5e43"),
    "en": ("vosk-model-small-en-us-0.15", "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"),
}
_BASE_URL = "https://alphacephei.com/vosk/models/"


def ensure_model(lang: str, models_dir: Path, progress: Callable[[str], None] = lambda s: None) -> Path:
    name, sha = MODELS[lang]
    target = models_dir / name
    if (target / "am").is_dir() or (target / "conf").is_dir():
        return target
    models_dir.mkdir(parents=True, exist_ok=True)
    archive = models_dir / f"{name}.zip.part"
    progress(f"downloading speech model {name} ...")
    log.info("downloading %s", name)
    with urllib.request.urlopen(_BASE_URL + name + ".zip", timeout=60) as r, open(archive, "wb") as f:
        shutil.copyfileobj(r, f)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != sha:
        archive.unlink()
        raise RuntimeError(f"{name}: checksum mismatch ({digest})")
    with zipfile.ZipFile(archive) as z:
        for member in z.namelist():
            if member.startswith(("/", "\\")) or ".." in Path(member).parts:
                raise RuntimeError(f"{name}: unsafe path in archive: {member}")
        z.extractall(models_dir)
    archive.unlink()
    return target


@dataclass(frozen=True)
class Partial:
    text: str
    language: str
    stable: str  # prefix that did not change over the last two partials


@dataclass(frozen=True)
class FastFinal:
    text: str
    language: str
    confidence: float  # mean word confidence, 0..1


def common_prefix_words(a: str, b: str) -> str:
    out = []
    for x, y in zip(a.split(), b.split()):
        if x != y:
            break
        out.append(x)
    return " ".join(out)


class _LangWorker:
    """One Vosk recognizer on its own thread; Vosk releases the GIL while decoding, so
    German and English decode in parallel and `accept()` never waits for them."""

    def __init__(self, lang: str, model) -> None:
        from vosk import KaldiRecognizer

        self.lang = lang
        self._model = model
        self._Kaldi = KaldiRecognizer
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.utterance = 0
        self.text = ""
        self._done: list[str] = []
        self._done_conf: list[float] = []
        self._final: dict[int, FastFinal] = {}
        self._final_ready = threading.Condition(self._lock)
        self._rec = None
        self._partial_at = 0.0
        threading.Thread(target=self._run, name=f"owc-vosk-{lang}", daemon=True).start()

    def reset(self, utterance: int) -> None:
        self._queue.put(("reset", utterance))

    def feed(self, utterance: int, pcm: bytes) -> None:
        self._queue.put(("audio", utterance, pcm))

    def request_final(self, utterance: int) -> None:
        self._queue.put(("final", utterance))

    def wait_final(self, utterance: int, timeout: float) -> FastFinal | None:
        with self._final_ready:
            self._final_ready.wait_for(lambda: utterance in self._final, timeout)
            return self._final.pop(utterance, None)

    def snapshot(self, utterance: int) -> str:
        with self._lock:
            return self.text if self.utterance == utterance else ""

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            kind, utt = item[0], item[1]
            if kind == "reset":
                rec = self._Kaldi(self._model, 16000)
                rec.SetWords(True)
                with self._lock:
                    self._rec, self.utterance, self.text = rec, utt, ""
                    self._done, self._done_conf = [], []
                continue
            if utt != self.utterance or self._rec is None:
                continue
            if kind == "audio":
                if self._rec.AcceptWaveform(item[2]):
                    res = json.loads(self._rec.Result())
                    if res.get("text"):
                        self._done.append(res["text"])
                        self._done_conf.extend(w.get("conf", 0.0) for w in res.get("result", []))
                    text = " ".join(self._done)
                elif self._queue.empty() or time.monotonic() - self._partial_at >= 0.3:
                    # A partial result costs about as much as decoding: skip it while behind.
                    self._partial_at = time.monotonic()
                    partial = json.loads(self._rec.PartialResult()).get("partial", "")
                    text = " ".join([*self._done, partial]).strip()
                else:
                    continue
                with self._lock:
                    self.text = text
            elif kind == "final":
                res = json.loads(self._rec.FinalResult())
                texts = [*self._done, res.get("text", "")]
                confs = self._done_conf + [w.get("conf", 0.0) for w in res.get("result", [])]
                result = FastFinal(" ".join(t for t in texts if t).strip(), self.lang,
                                   float(np.mean(confs)) if confs else 0.0)
                with self._final_ready:
                    self.text = result.text
                    self._final[utt] = result
                    self._final_ready.notify_all()


class StreamingRecognizer:
    """Feed 16 kHz float32 audio of one utterance; get partials as they change.

    Partials shown to the person come from the language of the previous utterance (the
    first guess is the first configured language); stop words and the stable prefixes
    used for early local actions are checked in every language; the final text comes
    from the language whose words carry the higher confidence.
    """

    settle_s = 0.25  # an unchanged partial counts as stable after this long
    chunk_s = 0.10  # decode in chunks: a partial result per 32 ms frame costs too much

    def __init__(self, model_paths: dict[str, Path], languages: list[str]) -> None:
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        self._workers = {lang: _LangWorker(lang, Model(str(model_paths[lang]))) for lang in languages}
        self.language = languages[0]
        self._utt = 0
        self.reset()

    def reset(self) -> None:
        self._utt += 1
        for w in self._workers.values():
            w.reset(self._utt)
        self._buffer: list[np.ndarray] = []
        self._buffered = 0
        self._prev: dict[str, str] = {lang: "" for lang in self._workers}
        self._stable: dict[str, str] = {lang: "" for lang in self._workers}
        self._changed_at: dict[str, float] = {lang: time.monotonic() for lang in self._workers}
        self._shown = ""

    def accept(self, samples: np.ndarray) -> Partial | None:
        """Returns a Partial when the shown hypothesis or its stable part changed."""
        self._buffer.append(samples)
        self._buffered += len(samples)
        if self._buffered >= self.chunk_s * 16000:
            pcm = (np.clip(np.concatenate(self._buffer), -1, 1) * 32767).astype("<i2").tobytes()
            self._buffer, self._buffered = [], 0
            for w in self._workers.values():
                w.feed(self._utt, pcm)
        now = time.monotonic()
        for lang, w in self._workers.items():
            text = w.snapshot(self._utt)
            if text != self._prev[lang]:
                self._stable[lang] = common_prefix_words(self._prev[lang], text)
                self._prev[lang] = text
                self._changed_at[lang] = now
            elif text and now - self._changed_at[lang] >= self.settle_s:
                # Words that stood unchanged for a moment are stable too.
                self._stable[lang] = text
        text = self._prev[self.language]
        key = text + "\x00" + self._stable[self.language]
        if not text or key == self._shown:
            return None
        self._shown = key
        return Partial(text=text, language=self.language, stable=self._stable[self.language])

    def stable_prefixes(self) -> dict[str, str]:
        return dict(self._stable)

    def any_partial(self) -> dict[str, str]:
        """Latest partial per language (stop words are checked in every language)."""
        return dict(self._prev)

    def final(self, timeout: float = 2.0) -> FastFinal:
        if self._buffer:
            pcm = (np.clip(np.concatenate(self._buffer), -1, 1) * 32767).astype("<i2").tobytes()
            self._buffer, self._buffered = [], 0
            for w in self._workers.values():
                w.feed(self._utt, pcm)
        for w in self._workers.values():
            w.request_final(self._utt)
        results = [r for w in self._workers.values() if (r := w.wait_final(self._utt, timeout)) is not None]
        if not results:
            return FastFinal("", self.language, 0.0)
        best = max(results, key=lambda r: (r.confidence, r.language == self.language))
        if best.text:
            self.language = best.language
        return best


class HybridStreaming:
    """A remote streaming recognizer for the text, with the local one always running
    beside it: the local one keeps the stop words independent of the network and takes
    over for the text whenever the remote one fails."""

    # The remote final normally comes ~30 ms after the end of speech is detected. Past this
    # it is late: the local final (~60 ms) is taken instead, unless the remote one arrives
    # meanwhile. Only complete finals count; an interim never becomes a request.
    remote_patience_s = 0.4

    def __init__(self, local: StreamingRecognizer, remote) -> None:
        self.local = local
        self.remote = remote
        self.remote_ok = True
        self._remote_stable = ""
        # A late remote final keeps waiting (up to its own timeout) beside the next utterance.
        self._finals = ThreadPoolExecutor(max_workers=2, thread_name_prefix="owc-remote-final")

    @property
    def language(self) -> str:
        return self.local.language

    def reset(self) -> None:
        self.local.reset()
        self._remote_stable = ""
        if self.remote_ok:
            self.remote.reset()

    def _check(self) -> None:
        if self.remote_ok and self.remote.error:
            self.remote_ok = False
            log.warning("remote recognizer failed (%s); using the local one", self.remote.error)

    def accept(self, samples: np.ndarray) -> Partial | None:
        lp = self.local.accept(samples)
        if not self.remote_ok:
            return lp
        rp = self.remote.accept(samples)
        self._check()
        if not self.remote_ok:
            return lp
        if rp is not None:
            self._remote_stable = rp.stable
        return rp

    def stable_prefixes(self) -> dict[str, str]:
        out = self.local.stable_prefixes()
        if self.remote_ok and self._remote_stable:
            out["remote"] = self._remote_stable
        return out

    def any_partial(self) -> dict[str, str]:
        out = self.local.any_partial()
        if self.remote_ok:
            out.update({f"remote-{k}": v for k, v in self.remote.any_partial().items()})
        return out

    def final(self) -> FastFinal:
        if not self.remote_ok:
            return self.local.final()
        pending = self._finals.submit(self.remote.final)
        try:
            remote = pending.result(timeout=self.remote_patience_s)
        except TimeoutError:
            local = self.local.final()
            if pending.done():  # it came while the local one was finishing: still the better text
                return self._use_remote(pending.result(), local)
            if local.text:
                log.warning("remote final late (over %.0f ms); using the local one", self.remote_patience_s * 1000)
                return local
            return self._use_remote(pending.result(), local)
        return self._use_remote(remote, None)

    def _use_remote(self, remote: FastFinal, local: FastFinal | None) -> FastFinal:
        self._check()
        if self.remote_ok and remote.text:
            return FastFinal(remote.text, remote.language, max(remote.confidence, 0.0))
        return local if local is not None else self.local.final()
