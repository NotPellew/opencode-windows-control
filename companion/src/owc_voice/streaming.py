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
import shutil
import urllib.request
import zipfile
from collections.abc import Callable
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


class StreamingRecognizer:
    """Feed 16 kHz float32 audio of one utterance; get partials as they change."""

    def __init__(self, model_paths: dict[str, Path], languages: list[str]) -> None:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        self._Kaldi = KaldiRecognizer
        self._models = {lang: Model(str(model_paths[lang])) for lang in languages}
        self._recs: dict = {}
        self._last: dict[str, str] = {}
        self._prev_best = ""
        self.reset()

    def reset(self) -> None:
        self._recs = {}
        for lang, model in self._models.items():
            r = self._Kaldi(model, 16000)
            r.SetWords(True)
            r.SetPartialWords(True)
            self._recs[lang] = r
        self._last = {lang: "" for lang in self._models}
        self._conf = {lang: 0.0 for lang in self._models}
        self._prev_best = ""
        self._done_text = {lang: [] for lang in self._models}
        self._done_conf = {lang: [] for lang in self._models}

    def accept(self, samples: np.ndarray) -> Partial | None:
        """Returns a Partial when the best hypothesis changed."""
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
        for lang, r in self._recs.items():
            if r.AcceptWaveform(pcm):
                # Vosk closed a segment on its own (a pause inside the utterance).
                res = json.loads(r.Result())
                if res.get("text"):
                    self._done_text[lang].append(res["text"])
                    self._done_conf[lang].extend(w.get("conf", 0.0) for w in res.get("result", []))
                self._last[lang] = " ".join(self._done_text[lang])
            else:
                res = json.loads(r.PartialResult())
                words = res.get("partial_result") or []
                confs = self._done_conf[lang] + [w.get("conf", 0.0) for w in words]
                self._conf[lang] = float(np.mean(confs)) if confs else 0.0
                self._last[lang] = " ".join([*self._done_text[lang], res.get("partial", "")]).strip()
        lang = self.best_language()
        text = self._last[lang]
        if not text or text == self._prev_best:
            return None
        stable = common_prefix_words(self._prev_best, text)
        self._prev_best = text
        return Partial(text=text, language=lang, stable=stable)

    def best_language(self) -> str:
        return max(self._conf, key=lambda k: (self._conf[k], k == next(iter(self._conf))))

    def any_partial(self) -> dict[str, str]:
        """Latest partial per language (stop words are checked in every language)."""
        return dict(self._last)

    def final(self) -> FastFinal:
        best: FastFinal | None = None
        for lang, r in self._recs.items():
            res = json.loads(r.FinalResult())
            texts = [*self._done_text[lang], res.get("text", "")]
            confs = self._done_conf[lang] + [w.get("conf", 0.0) for w in res.get("result", [])]
            cand = FastFinal(" ".join(t for t in texts if t).strip(), lang, float(np.mean(confs)) if confs else 0.0)
            if best is None or cand.confidence > best.confidence:
                best = cand
        assert best is not None
        return best
