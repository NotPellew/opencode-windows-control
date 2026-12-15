"""Endpointing on synthetic probabilities, and the real VAD on recorded fixtures."""

from pathlib import Path

import numpy as np
import pytest

from owc_voice.audio import read_wav
from owc_voice.vad import FRAME, FRAME_SECONDS, Endpointer, EndpointConfig, SileroVad, frames_of

FIXTURES = Path(__file__).parent / "fixtures"
SILENT = np.zeros(FRAME, dtype=np.float32)


def run(probs: list[float], config: EndpointConfig | None = None):
    e = Endpointer(config or EndpointConfig())
    out = []
    for p in probs:
        u = e.push(SILENT, p)
        if u is not None:
            out.append(u)
    return out


def frames(seconds: float) -> int:
    return round(seconds / FRAME_SECONDS)


def test_one_utterance_ends_after_the_silence():
    probs = [0.0] * 10 + [0.9] * frames(1.5) + [0.0] * frames(1.0)
    (u,) = run(probs)
    assert u.start_frame == 10
    assert u.speech_end_frame == 10 + frames(1.5)
    # 650 ms of silence after a utterance longer than the hesitation limit
    assert (u.end_frame - u.speech_end_frame) * FRAME_SECONDS == pytest.approx(0.65, abs=FRAME_SECONDS)


def test_short_utterance_waits_longer_for_a_hesitation():
    probs = [0.9] * frames(0.6) + [0.0] * frames(2.0)
    (u,) = run(probs)
    assert (u.end_frame - u.speech_end_frame) * FRAME_SECONDS == pytest.approx(1.1, abs=FRAME_SECONDS)


def test_a_click_is_not_an_utterance():
    assert run([0.0] * 5 + [0.95] * 3 + [0.0] * 60) == []  # 96 ms voiced < 200 ms


def test_isolated_spikes_do_not_start_speech():
    assert run([0.9, 0.0, 0.0, 0.9, 0.0] * 20) == []


def test_pre_roll_is_kept():
    probs = [0.0] * 30 + [0.9] * frames(1.0) + [0.0] * frames(2.0)
    (u,) = run(probs)
    pre_roll_frames = round(0.32 / FRAME_SECONDS)
    assert len(u.audio) // FRAME >= (u.end_frame - u.start_frame) + pre_roll_frames - 3


def test_max_length_cuts():
    (u, *_) = run([0.9] * frames(31), EndpointConfig(max_utterance_s=5))
    assert u.truncated and u.duration_s <= 5.1


@pytest.mark.parametrize(
    "name, min_s, max_s",
    [("de_gruss.wav", 2.0, 4.0), ("de_stopp.wav", 0.2, 2.0), ("en_downloads.wav", 1.5, 3.5)],
)
def test_silero_finds_each_spoken_fixture(name, min_s, max_s):
    audio = np.concatenate([np.zeros(8000, np.float32), read_wav(FIXTURES / name), np.zeros(32000, np.float32)])
    vad, e = SileroVad(), Endpointer()
    utts = [u for f in frames_of(audio) if (u := e.push(f, vad(f))) is not None]
    assert len(utts) == 1
    assert min_s <= utts[0].duration_s <= max_s


def test_silero_ignores_silence_and_hum():
    t = np.arange(16000 * 3) / 16000
    hum = (0.05 * np.sin(2 * np.pi * 50 * t)).astype(np.float32)
    vad, e = SileroVad(), Endpointer()
    assert [u for f in frames_of(hum) if (u := e.push(f, vad(f)))] == []


@pytest.mark.parametrize(
    "levels, silent",
    [
        ([-120.0] * 21, True),  # exact zeros (privacy block) for 2 s
        ([-90.0] * 21, True),  # a hardware-muted array, as measured on a test laptop
        ([-90.0] * 19, False),  # under 2 s
        ([-70.0] * 30, False),  # a quiet room through a working microphone
        ([-90.0] * 15 + [-60.0] + [-90.0] * 15, False),  # a sound restarts the count
    ],
)
def test_silence_is_reported_after_two_seconds_below_the_noise_floor(levels, silent):
    from owc_voice.audio import SilenceWatch

    watch = SilenceWatch()
    results = [watch.observe(level, i * 0.1) for i, level in enumerate(levels)]
    assert results[-1] is silent


def test_a_closed_microphone_does_not_count_as_silence():
    from owc_voice.audio import SilenceWatch

    watch = SilenceWatch()
    for i in range(15):
        watch.observe(-120.0, i * 0.1)
    assert watch.observe(-120.0, 10.0) is False  # reopened after a gap: the count starts again
