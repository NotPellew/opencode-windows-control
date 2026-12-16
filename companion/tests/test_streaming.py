import time

import pytest

from owc_voice.streaming import FastFinal, HybridStreaming


class Slow:
    """A recognizer whose final takes `delay` seconds and gives `text` (empty = none)."""

    def __init__(self, text: str, delay: float, language: str) -> None:
        self.text, self.delay, self.language = text, delay, language
        self.error = None
        self.finals = 0

    def final(self) -> FastFinal:
        self.finals += 1
        time.sleep(self.delay)
        return FastFinal(self.text, self.language, 0.9 if self.text else 0.0)


@pytest.mark.parametrize(
    "remote, local, expected, at_most_s",
    [
        # The remote final in time: it is the text.
        (("remote words", 0.02), ("local words", 0.01), "remote", 0.2),
        # Late: the local final is taken without waiting for the remote one's timeout.
        (("remote words", 1.5), ("local words", 0.01), "local", 0.4),
        # It comes while the local one is finishing: still preferred.
        (("remote words", 0.2), ("local words", 0.3), "remote", 0.5),
        # Late, and the local one has nothing: wait for the remote one after all.
        (("remote words", 0.5), ("", 0.01), "remote", 0.8),
        # On time but empty (only an unfinished interim): the local final.
        (("", 0.02), ("local words", 0.01), "local", 0.2),
    ],
)
def test_a_late_remote_final_falls_back_to_the_local_one_early(remote, local, expected, at_most_s):
    r, l = Slow(*remote, language="remote"), Slow(*local, language="local")
    hybrid = HybridStreaming(l, r)  # type: ignore[arg-type]  # stands in for StreamingRecognizer
    hybrid.remote_patience_s = 0.1
    t0 = time.monotonic()
    result = hybrid.final()
    took = time.monotonic() - t0
    assert result.language == expected
    assert took < at_most_s
    assert l.finals <= 1
