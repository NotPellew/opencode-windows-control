"""Restore every fixture to its seed state: chats, games and the log.

    uv run python fixtures/reset.py [--state-dir fixtures/state]

If a server uses the state dir, this sends it POST /reset (it finds the port in <state-dir>/server.json).
Otherwise it deletes the state files, so the next start begins fresh.
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from serve import DEFAULT_STATE_DIR, HOST, SERVER_MARKER, running_port  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    args = parser.parse_args()
    port = running_port(args.state_dir)
    if port is not None:
        request = urllib.request.Request(f"http://{HOST}:{port}/reset", data=b"", method="POST",
                                         headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            print(f"Reset via the server on port {port}: {response.read().decode('utf-8')}")
        return
    for name in ("state.json", "log.jsonl", SERVER_MARKER):
        (args.state_dir / name).unlink(missing_ok=True)
    print(f"No server uses {args.state_dir}; deleted its state files. The next start begins fresh.")


if __name__ == "__main__":
    main()
