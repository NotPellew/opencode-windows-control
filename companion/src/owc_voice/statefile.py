"""The run-state file the desktop plugin reads before every desktop call.

Contract (the plugin enforces it; the companion only writes it):
`%LOCALAPPDATA%\\opencode-windows-control\\state.json` =
`{"sessionID": "...", "run": <int>, "mode": "provisional"|"final"|"stopped", "updatedAt": <ms epoch>}`

- "stopped": the plugin refuses every desktop call in that session.
- "provisional": the request is still being spoken; risky calls are refused outright.
- "final": the normal confirmation flow.

Written atomically (temporary file, then rename) on every change.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from enum import Enum
from pathlib import Path


class Mode(Enum):
    PROVISIONAL = "provisional"
    FINAL = "final"
    STOPPED = "stopped"


def default_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "opencode-windows-control" / "state.json"


class StateFile:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_path()
        self._lock = threading.Lock()
        self.session_id: str | None = None
        self.run = 0
        self.mode = Mode.STOPPED

    def write(self, session_id: str, run: int, mode: Mode) -> None:
        with self._lock:
            payload = {"sessionID": session_id, "run": run, "mode": mode.value, "updatedAt": int(time.time() * 1000)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="state.", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
                # os.replace is an atomic rename on the same volume, also on Windows.
                for attempt in range(20):
                    try:
                        os.replace(tmp, self.path)
                        # What is in memory is what is on disk.
                        self.session_id, self.run, self.mode = session_id, run, mode
                        break
                    except PermissionError:  # a reader has the file open without sharing delete
                        time.sleep(0.005 * (attempt + 1))
                else:
                    raise PermissionError(f"could not replace {self.path}")
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

    def read(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
