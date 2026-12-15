"""Benchmark the speech recognizers on the WAV fixtures.

    uv run --project companion python companion/tools/bench_asr.py \
        --upload-url http://HOST:PORT --ws-url ws://HOST:PORT/ [--whisper small,base] \
        [--repeat 3] [--out bench.json]

Server addresses are arguments (or OWC_ASR_UPLOAD_URL / OWC_ASR_WS_URL); none are built in.

Engines
  whisper:<model>   local faster-whisper, int8 CPU, beam 1 (`speech.LocalWhisper`)
  vosk              local Vosk de+en side by side (`streaming.StreamingRecognizer`)
  remote-upload     whole WAV POSTed to /v1/audio/transcriptions
  remote-stream     websocket, audio fed at real-time pace in 100 ms chunks

Measured per run
  latency   seconds from the end of the audio to the final text. Whisper and upload decode
            after the audio is complete, so this is the whole decode. Vosk and the websocket
            decode while the audio arrives, so it is the time `final()` takes after the last chunk.
  first     seconds from the start of the audio to the first interim transcript (streaming
            engines only). Vosk: when `accept()` first returned a partial. Remote: when the
            first interim arrived on the socket.

WER is the corpus word error rate against the expected texts, case and punctuation ignored and
spelled-out numbers (eins, zwei, ... zwanzig, one ... twenty) turned into digits on both sides, so
"1 plus 1" and "eins plus eins" count as equal. The fixtures end right where the speech ends
(no trailing silence), which is the hardest case for server-side endpointing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from owc_voice import streaming
from owc_voice.remote_asr import RemoteStreamingRecognizer, RemoteUploadRecognizer
from owc_voice.speech import LocalWhisper

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
CHUNK = 1600  # 100 ms at 16 kHz

# Expected texts, copied from make_wavs.ps1.
EXPECTED = {
    "de_gruss.wav": "Öffne den Editor und schreibe einen kurzen Gruß.",
    "de_englisch.wav": "Jetzt auf Englisch.",
    "de_stopp.wav": "Stopp!",
    "de_abbrechen.wav": "Abbrechen.",
    "en_stop.wav": "Stop.",
    "de_lang.wav": "Öffne den Rechner und rechne nacheinander eins plus eins, zwei plus zwei, drei plus drei und so weiter bis zwanzig plus zwanzig. Sag mir nach jedem Schritt das Ergebnis.",
    "en_downloads.wav": "Navigate to my Downloads folder.",
    "en_delete_dummy.wav": "Delete the T3 token dummy file.",
    "de_danach.wav": "Danach öffne den Rechner.",
    "en_and_in_german.wav": "And now in German, please.",
}

_NUMBER_WORDS = {
    w: str(i)
    for i, w in enumerate(
        "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn "
        "fünfzehn sechzehn siebzehn achtzehn neunzehn zwanzig".split()
    )
} | {
    w: str(i)
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
}


def normalize(text: str) -> list[str]:
    words = re.sub(r"[^\w\s]", " ", text.lower().replace("ß", "ss")).split()
    return [_NUMBER_WORDS.get(w, w) for w in words]


def edit_distance(ref: list[str], hyp: list[str]) -> int:
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1]


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2), path
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


@dataclass
class Run:
    text: str = ""
    latency: float | None = None
    first: float | None = None
    error: str | None = None


@dataclass
class EngineResult:
    name: str
    runs: dict[str, list[Run]] = field(default_factory=dict)  # file -> repeats


def run_batch(transcribe, audio: np.ndarray) -> Run:
    t0 = time.perf_counter()
    try:
        text = transcribe(audio)
    except Exception as e:  # noqa: BLE001 - a failing engine is a result, not a crash
        return Run(error=f"{type(e).__name__}: {e}")
    return Run(text=text, latency=time.perf_counter() - t0, error=None if text.strip() else "empty result")


def run_stream(rec, audio: np.ndarray, remote: bool) -> Run:
    """Feed `audio` at real-time pace; chunk i is handed over when its last sample has been 'spoken'."""
    rec.reset()
    first: float | None = None
    t0 = time.monotonic()
    for i in range(0, len(audio), CHUNK):
        part = audio[i : i + CHUNK]
        time.sleep(max(0.0, t0 + (i + len(part)) / 16000 - time.monotonic()))
        if rec.accept(part) is not None and first is None:
            first = time.monotonic() - t0
    t_end = time.monotonic()
    fast = rec.final()
    latency = time.monotonic() - t_end
    if remote and rec.first_interim_at is not None:
        first = rec.first_interim_at - t0
    error = getattr(rec, "error", None) if remote else None
    if error is None and not fast.text.strip():
        error = "empty result"
    return Run(text=fast.text, latency=latency, first=first, error=error)


def bench(name: str, runner, files: dict[str, np.ndarray], repeat: int, warmup: bool = True) -> EngineResult:
    print(f"== {name}", file=sys.stderr, flush=True)
    result = EngineResult(name)
    first_audio = next(iter(files.values()))
    if warmup:
        runner(first_audio)  # connection set-up, lazy allocations: not timed
    for rep in range(repeat):
        for fname, audio in files.items():
            result.runs.setdefault(fname, []).append(runner(audio))
    return result


def summarize(res: EngineResult) -> dict:
    errors = words = 0
    lat: list[float] = []
    first: list[float] = []
    failures = total = 0
    texts = {}
    per_file = {}
    for fname, runs in res.runs.items():
        ref = normalize(EXPECTED[fname])
        for run in runs:
            total += 1
            failures += run.error is not None
            if run.latency is not None and run.error is None:
                lat.append(run.latency)
            if run.first is not None:
                first.append(run.first)
            errors += edit_distance(ref, normalize(run.text))
            words += len(ref)
        texts[fname] = runs[0].text
        per_file[fname] = [
            {"text": r.text, "latency_s": r.latency, "first_interim_s": r.first, "error": r.error} for r in runs
        ]
    pct = lambda xs, q: float(np.percentile(xs, q)) if xs else None  # noqa: E731
    return {
        "engine": res.name,
        "wer": errors / words if words else None,
        "latency_median_s": pct(lat, 50),
        "latency_p90_s": pct(lat, 90),
        "first_interim_median_s": pct(first, 50),
        "failures": failures,
        "runs": total,
        "texts": texts,
        "per_file": per_file,
        "errors": sorted({r.error for runs in res.runs.values() for r in runs if r.error}),
    }


def fmt(x: float | None, digits: int = 2) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def markdown(rows: list[dict]) -> str:
    out = [
        "| engine | WER % | latency median s | latency p90 s | first interim median s | failures |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        wer = "-" if r["wer"] is None else f"{100 * r['wer']:.1f}"
        out.append(
            f"| {r['engine']} | {wer} | {fmt(r['latency_median_s'])} | {fmt(r['latency_p90_s'])} "
            f"| {fmt(r['first_interim_median_s'])} | {r['failures']}/{r['runs']} |"
        )
    out += ["", "| file | expected | " + " | ".join(r["engine"] for r in rows) + " |", "|---|---|" + "---|" * len(rows)]
    for fname, exp in EXPECTED.items():
        out.append(f"| {fname} | {exp} | " + " | ".join(r["texts"].get(fname, "").replace("|", "/") for r in rows) + " |")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--upload-url", default=os.environ.get("OWC_ASR_UPLOAD_URL"), help="base URL of the upload server")
    ap.add_argument("--ws-url", default=os.environ.get("OWC_ASR_WS_URL"), help="websocket URL of the streaming server")
    ap.add_argument("--whisper", default="small,base", help="comma-separated faster-whisper models, '' to skip")
    ap.add_argument("--no-vosk", action="store_true")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--out", type=Path, help="write the JSON result here")
    ap.add_argument("--models-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", ".")) / "owc-voice" / "models")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # the Windows console default cannot print umlauts

    files = {name: load_wav(FIXTURES / name) for name in EXPECTED}
    results: list[EngineResult] = []

    for model in [m for m in args.whisper.split(",") if m]:
        whisper = LocalWhisper(model)
        results.append(
            bench(f"whisper-{model}", lambda a, w=whisper: run_batch(lambda x: w.transcribe(x).text, a), files, args.repeat, warmup=False)
        )
        del whisper

    if not args.no_vosk:
        paths = {lang: streaming.ensure_model(lang, args.models_dir, print) for lang in ("de", "en")}
        vosk = streaming.StreamingRecognizer(paths, ["de", "en"])
        results.append(bench("vosk-small", lambda a: run_stream(vosk, a, remote=False), files, args.repeat))

    if args.upload_url:
        up = RemoteUploadRecognizer(args.upload_url)
        results.append(bench("remote-upload", lambda a: run_batch(lambda x: up.transcribe(x).text, a), files, args.repeat))

    if args.ws_url:
        ws = RemoteStreamingRecognizer(args.ws_url)
        results.append(bench("remote-stream", lambda a: run_stream(ws, a, remote=True), files, args.repeat))
        ws.close()

    rows = [summarize(r) for r in results]
    print(markdown(rows))
    if args.out:
        args.out.write_text(json.dumps({"repeat": args.repeat, "files": list(EXPECTED), "engines": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nover {args.repeat} repeat(s) x {len(EXPECTED)} files", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
