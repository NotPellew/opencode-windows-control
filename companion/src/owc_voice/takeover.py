"""The person taking the desktop back is a Stop.

While the AI holds the desktop, Windows-MCP swallows the person's mouse and keyboard
(a click on the pop-up included) until they take it back: by moving the mouse far
enough or with Ctrl+Alt+Shift+Backspace. Windows-MCP then reports the control state
"user". The companion polls that state while a run is active and stops the run when it
changes from "ai" to the person, so any deliberate touch stops the agent.
"""

from __future__ import annotations

# Windows-MCP states that mean the person has (or is getting) the desktop back.
TAKEN_BACK = frozenset({"user", "takeover_pending"})


class TakeoverWatch:
    """Fed the polled control state; says when it went from the AI to the person."""

    def __init__(self) -> None:
        self._last: str | None = None

    def observe(self, state: str | None) -> bool:
        took = self._last == "ai" and state in TAKEN_BACK
        if state is not None:  # a failed poll keeps the last known state
            self._last = state
        return took

    def reset(self) -> None:
        self._last = None
