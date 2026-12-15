"""The companion's own Windows-MCP server.

The companion starts Windows-MCP over loopback HTTP with a random bearer key and points
the OpenCode plugin at it (the plugin's `url` option). Because the companion owns the
process it can hand desktop control back itself, without the model: it calls
`ControlStatus(release=true)` directly over MCP, and if Windows-MCP does not answer in
time it kills the process (its input hooks die with it) and starts a new one.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from .procs import Job, free_port, kill_tree, new_secret

log = logging.getLogger(__name__)

_PROTOCOL = "2025-06-18"


def find_windows_mcp() -> list[str]:
    exe = shutil.which("windows-mcp")
    if exe:
        return [exe]
    uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "windows-mcp"]
    raise FileNotFoundError("windows-mcp not found: run `uv tool install windows-mcp`")


class McpHttpClient:
    """Just enough of the MCP streamable-HTTP client to call tools."""

    def __init__(self, url: str, key: str, timeout: float = 5.0) -> None:
        self.url = url
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self._client = httpx.Client(timeout=timeout)
        self._session: str | None = None
        self._id = 0
        self._lock = threading.Lock()

    def _post(self, body: dict, timeout: float | None = None) -> dict | None:
        headers = dict(self._headers)
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        r = self._client.post(self.url, json=body, headers=headers, timeout=timeout or httpx.USE_CLIENT_DEFAULT)
        if r.status_code == 404 and self._session:
            raise _SessionGone()
        r.raise_for_status()
        if sid := r.headers.get("mcp-session-id"):
            self._session = sid
        if "id" not in body:
            return None
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    msg = json.loads(line[5:].strip())
                    if msg.get("id") == body["id"]:
                        return msg
            raise RuntimeError("no response in event stream")
        return r.json()

    def _initialize(self) -> None:
        self._session = None
        self._id += 1
        self._post({
            "jsonrpc": "2.0", "id": self._id, "method": "initialize",
            "params": {"protocolVersion": _PROTOCOL, "capabilities": {}, "clientInfo": {"name": "owc-voice", "version": "0.1.0"}},
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, name: str, arguments: dict, timeout: float | None = None) -> dict:
        with self._lock:
            for attempt in range(2):
                try:
                    if self._session is None:
                        self._initialize()
                    self._id += 1
                    msg = self._post(
                        {"jsonrpc": "2.0", "id": self._id, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
                        timeout=timeout,
                    )
                    break
                except _SessionGone:
                    self._session = None
                    if attempt:
                        raise
            assert msg is not None
            if "error" in msg:
                raise RuntimeError(f"{name}: {msg['error']}")
            result = msg["result"]
            if result.get("isError"):
                raise RuntimeError(f"{name}: {json.dumps(result.get('content'), ensure_ascii=False)[:200]}")
            return result.get("structuredContent") or {"content": result.get("content")}


class _SessionGone(Exception):
    pass


# Windows-MCP control states in which the AI does not hold the desktop ("ai" is the one that does).
RELEASED_STATES = frozenset({"ready", "user", "disabled", "unavailable"})


class WindowsMcp:
    def __init__(self, job: Job, exclude_process: str, environment: dict[str, str] | None = None,
                 log_dir: Path | None = None, config_path: Path | None = None) -> None:
        self._config_path = config_path
        self._job = job
        self._exclude = exclude_process
        self._extra_env = environment or {}
        self._log_dir = log_dir
        self.port = free_port()
        self.key = new_secret()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self._proc: subprocess.Popen | None = None
        self._client = McpHttpClient(self.url, self.key)
        self._restart_lock = threading.Lock()
        self.killed = False  # stopped on purpose until revive()

    def start(self, wait_s: float = 30.0) -> None:
        env = dict(os.environ)
        env.update({
            "ANONYMIZED_TELEMETRY": "false",
            "WINDOWS_MCP_AUTH_KEY": self.key,
            # Keep the pop-up out of the agent's element list and window list.
            "WINDOWS_MCP_EXCLUDE_PROCESSES": self._exclude,
        })
        env.update(self._extra_env)
        out = subprocess.DEVNULL
        if self._log_dir:
            out = open(self._log_dir / "windows-mcp.log", "ab")  # noqa: SIM115 - lives as long as the process
        extra = ["--config", str(self._config_path)] if self._config_path else []
        self._proc = subprocess.Popen(
            [*find_windows_mcp(), "serve", "--transport", "streamable-http", "--host", "127.0.0.1", "--port", str(self.port), *extra],
            env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._job.assign(self._proc)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"windows-mcp exited with {self._proc.returncode}")
            try:
                self._client = McpHttpClient(self.url, self.key)
                self.status(timeout=2)
                log.info("windows-mcp ready on port %d", self.port)
                return
            except Exception:
                time.sleep(0.3)
        raise TimeoutError("windows-mcp did not start")

    def watcher(self) -> McpHttpClient:
        """A separate client for polling, so a poll never delays a release."""
        return McpHttpClient(self.url, self.key)

    def status(self, timeout: float = 3.0) -> dict:
        return self._client.call("ControlStatus", {}, timeout=timeout)

    def release(self, timeout: float = 1.5) -> str:
        """Hand desktop control back to the person. Returns how it was done."""
        if self.killed:
            return "killed"
        try:
            state = self._client.call("ControlStatus", {"release": True}, timeout=timeout)
            if state.get("state") not in RELEASED_STATES:
                raise RuntimeError(f"still {state.get('state')!r} after release")
            log.info("windows-mcp control released: state=%s", state.get("state"))
            return f"released:{state.get('state')}"
        except Exception as e:
            if self.killed:
                return "killed"
            log.warning("ControlStatus(release) failed (%s); restarting windows-mcp", e)
            self.restart()
            return "restarted"

    def restart(self) -> None:
        with self._restart_lock:
            if self.killed:
                return
            if self._proc is not None:
                kill_tree(self._proc)  # its input hooks die with it
            self.start()

    def kill(self) -> str:
        """Take the desktop tools away (and their input hooks) until revive()."""
        with self._restart_lock:
            self.killed = True
            if self._proc is not None:
                kill_tree(self._proc)
                self._proc = None
        log.warning("windows-mcp stopped")
        return "killed"

    def revive(self) -> None:
        with self._restart_lock:
            if not self.killed:
                return
            self.killed = False
            self.start()
        log.info("windows-mcp started again")

    def stop(self) -> None:
        if self._proc is not None:
            kill_tree(self._proc)
            self._proc = None
