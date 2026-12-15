"""Restore every fixture to its seed state: chats, games and the log.

    uv run python fixtures/reset.py [--port 8770] [--state-dir fixtures/state]

With the server running this sends POST /reset. Without it, it deletes the state files, so the next start
begins fresh.
"""

from __future__ import annotations

import argparse
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--state-dir", type=Path, default=HERE / "state")
    args = parser.parse_args()
    request = urllib.request.Request(f"http://127.0.0.1:{args.port}/reset", data=b"", method="POST",
                                     headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            print(f"Reset via running server: {response.read().decode('utf-8')}")
            return
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, ConnectionRefusedError):
            sys.exit(f"Reset failed: {exc}")
    for name in ("state.json", "log.jsonl"):
        (args.state_dir / name).unlink(missing_ok=True)
    print(f"No server on port {args.port}; deleted the state files. The next start begins fresh.")


if __name__ == "__main__":
    main()
