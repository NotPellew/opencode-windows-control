"""Takeover detection from polled Windows-MCP control states (no desktop)."""

import pytest

from owc_voice.takeover import TakeoverWatch


@pytest.mark.parametrize(
    "states, stops",
    [
        (["ai", "ai", "user"], [False, False, True]),  # the person moved the mouse far enough
        (["ai", "takeover_pending"], [False, True]),  # Ctrl+Alt+Shift+Backspace
        (["ai", None, "user"], [False, False, True]),  # a failed poll in between
        (["ready", "user"], [False, False]),  # the person used the mouse while the AI did not hold it
        (["ai", "ready", "user"], [False, False, False]),  # released (an approval), then the person clicked
        (["user", "ai", "ai"], [False, False, False]),
        (["ai", "user", "user"], [False, True, False]),  # stops once
    ],
)
def test_only_a_change_from_the_ai_to_the_person_stops(states, stops):
    watch = TakeoverWatch()
    assert [watch.observe(s) for s in states] == stops


def test_a_reset_forgets_the_ai_state():
    watch = TakeoverWatch()
    watch.observe("ai")
    watch.reset()
    assert watch.observe("user") is False
