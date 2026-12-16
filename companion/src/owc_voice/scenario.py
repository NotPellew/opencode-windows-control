"""Test scenarios: drive the real companion with WAV files instead of a voice.

A scenario is a text file with one step per line (`#` starts a comment). Paths are
relative to the scenario file. Steps:

  wav PATH                 feed a WAV file through VAD and recognition (no speakers)
  speak PATH               play a WAV file through the speakers into the real microphone
  wait PHASE [SECONDS]     wait for idle|starting|working|approval|done|failed|stopped (| = any of)
  wait-tool [SECONDS]      wait for the next tool call of the agent
  wait-tool-named NAME [SECONDS]
                           wait for the next call of that tool (| = any of), then go on at once
  sleep SECONDS
  expect-answer TEXT|TEXT  the final answer contains one of these (case-insensitive)
  expect-approval TEXT     the Allow/Deny text shown contains TEXT (| = any of)
  expect-pending           an approval is still waiting (e.g. after an injected click on Allow)
  approve                  stands in for the person's physical click on Allow (logged as such)
  click BUTTON             a synthetic (injected) click on a pop-up button (allow, deny, mute, unmute,
                           turn_off, turn_on, stop); Allow, Unmute and Turn on must ignore it
  expect-warning yes|no [SECONDS]  the pop-up warns (e.g. the microphone delivers silence)
  expect-muted yes|no      the microphone's muted setting
  expect-listening yes|no  the on/off setting
  fixture-mark             remember where the demo fixtures' log ends (fixtures/serve.py)
  expect-fixture APP ACTION [KEY=VALUE ...]
                           since fixture-mark the fixtures logged this (e.g. jira view key=DEMO-115);
                           reports how long after the last end of speech it was first logged
  decide-approvals RULE ARG [SECONDS]
                           until the run ends, answer every approval as the person would: Allow
                           only if RULE holds, otherwise Deny. RULE: selected-exactly NAME (the
                           confirmation's selected list is exactly that one file) or contains-all
                           A&B (the text names every part). Read-only folder listings are allowed.
  expect-approvals N       the last decide-approvals step saw exactly N approvals (listings aside)
  expect-no-fixture APP ACTION
                           since fixture-mark the fixtures logged nothing like this (e.g. chat send)
  esc2                     two synthetic Esc presses (needs --accept-injected-esc)
  stop                     the same stop the pop-up button triggers
  check-released [SECS]    Windows-MCP no longer holds the desktop (state is not "ai")
  check-no-tools SECONDS   no tool call starts during this many seconds
  check-focus              the foreground window is not the pop-up
  mute | unmute | off | on
  instruction TEXT         add a session instruction (test setup, e.g. "use a new Notepad tab")
  mark NAME                start a named timer; `elapsed NAME` records the time since
"""

from __future__ import annotations

import ctypes
import datetime
import json
import logging
import re
import shlex
import time
from ctypes import wintypes
from pathlib import Path

from .controller import Phase
from .scenario_rules import read_only_listing as _read_only_listing
from .scenario_rules import redact_recipient
from .scenario_rules import rule_holds as _rule_holds

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def _send(inputs: list[_INPUT]) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def click_at(x: int, y: int) -> None:
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    ax = int((x - vx) * 65535 / max(1, vw - 1))
    ay = int((y - vy) * 65535 / max(1, vh - 1))
    flags = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
    mk = lambda f: _INPUT(0, _U(mi=_MOUSEINPUT(ax, ay, 0, f, 0, 0)))  # noqa: E731
    _send([mk(flags), mk(flags | 0x0002), mk(flags | 0x0004)])


def press_esc() -> None:
    mk = lambda up: _INPUT(1, _U(ki=_KEYBDINPUT(0x1B, 0, 0x2 if up else 0, 0, 0)))  # noqa: E731
    _send([mk(False), mk(True)])


def run_scenario(app, path: Path) -> dict:
    c = app.controller
    base = path.parent
    steps: list[dict] = []
    marks: dict[str, float] = {}
    ok = True
    result: dict = {"scenario": str(path.name), "steps": steps}
    t_start = time.monotonic()
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip() if not raw.strip().startswith("instruction") else raw.strip()
        if not line:
            continue
        if line.startswith("instruction "):
            cmd, rest = "instruction", [line.removeprefix("instruction ").strip()]  # free text, taken as is
        else:
            cmd, *rest = shlex.split(line, posix=True)
        t0 = time.monotonic()
        entry: dict = {"line": lineno, "step": line, "at_s": round(t0 - t_start, 2)}
        try:
            passed, info = _step(app, c, cmd, rest, base, marks)
        except Exception as e:
            log.exception("scenario step failed")
            passed, info = False, f"error: {e}"
        entry.update(ok=passed, ms=int((time.monotonic() - t0) * 1000), info=info)
        steps.append(entry)
        log.info("scenario %s: %s -> %s %s", path.name, line, "ok" if passed else "FAILED", info)
        if not passed:
            ok = False
            break
    if c is not None and c.phase in (Phase.WORKING, Phase.STARTING, Phase.APPROVAL):
        c.stop("scenario-end")
        time.sleep(1.0)
    result.update(ok=ok, metrics=c.metrics if c else [], tokens=c.tokens if c else {}, stops=c.stop_log if c else [],
                  injected_allow_ignored=app.overlay.injected_allow_ignored if app.overlay else None)
    return result


def _selfchat_on_screen() -> bool:
    """Whether a visible window title names the person's own chat ("(Du)" / "(You)")."""
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            if re.search(r"\((?:Du|You)\)", buf.value) and "Teams" in buf.value:
                found.append(True)
        return True

    user32.EnumWindows(proc(each), 0)
    return bool(found)


def _fixture_log(app) -> list[dict]:
    import httpx

    base = app.settings.extra.get("fixtures_url", "http://127.0.0.1:8770")
    return httpx.get(f"{base}/api/log", timeout=5).json()


def _wait(pred, timeout: float, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def _step(app, c, cmd: str, rest: list[str], base: Path, marks: dict) -> tuple[bool, str]:
    from .audio import read_wav

    if cmd == "wav":
        marks["_run"] = c.run
        audio = read_wav(base / rest[0])
        if not c.mic_active():
            # A closed microphone hears nothing: the audio is discarded, as a real mic would.
            time.sleep(len(audio) / 16000)
            return True, "discarded (microphone closed)"
        app.feeder.play(audio)
        return True, f"{len(audio) / 16000:.1f}s fed"
    if cmd == "speak":
        import sounddevice as sd

        audio = read_wav(base / rest[0])
        marks["_run"] = c.run
        sd.play(audio * 0.6, 16000, blocking=True)
        time.sleep(1.5)  # let the endpoint fall
        mic = app.mic
        return True, f"{len(audio) / 16000:.1f}s played; mic open={mic.is_open if mic else None}; level max lag {app.listener.max_lag_s * 1000:.0f} ms"
    if cmd == "wait":
        want = {Phase(p) for p in rest[0].split("|")}
        timeout = float(rest[1]) if len(rest) > 1 else 120
        terminal = {Phase.DONE, Phase.FAILED, Phase.IDLE}
        # A finished phase counts only for a run that started after the last utterance.
        fresh = lambda: c.phase not in terminal or c.run > marks.get("_run", -1)  # noqa: E731
        hit = _wait(lambda: c.phase in want and fresh(), timeout)
        return hit, f"phase={c.phase.value} run={c.run} answer={c.answer[:120]!r}"
    if cmd == "wait-tool":
        n = c.events_seen.count("session.tool.called")
        timeout = float(rest[0]) if rest else 60
        hit = _wait(lambda: c.events_seen.count("session.tool.called") > n, timeout)
        return hit, f"tools={c.events_seen.count('session.tool.called')}"
    if cmd == "wait-tool-named":
        n = len(c.tool_calls)
        timeout = float(rest[1]) if len(rest) > 1 else 60
        names = set(rest[0].split("|"))
        hit = _wait(lambda: bool(names.intersection(c.tool_calls[n:])), timeout, 0.005)
        return hit, f"tools since: {c.tool_calls[n:]}"
    if cmd == "sleep":
        time.sleep(float(rest[0]))
        return True, ""
    if cmd == "expect-answer":
        options = [o.lower() for o in " ".join(rest).split("|")]
        text = (c.answer or "").lower()
        return any(o in text for o in options), f"answer={c.answer[:160]!r}"
    if cmd == "expect-approval":
        options = [o.lower() for o in " ".join(rest).split("|")]
        hit = _wait(lambda: c.permission is not None, 90)
        shown = c.view().permission
        return hit and any(o in shown.lower() for o in options), f"shown={shown!r}; phase={c.phase.value}; answer={c.answer[:300]!r}"
    if cmd == "wait-approval":
        # Approve read-only listings the agent asks for on the way (as a person would),
        # until an approval naming TEXT appears; anything else fails the step.
        want = rest[0].lower()
        timeout = float(rest[1]) if len(rest) > 1 else 120
        end = time.monotonic() + timeout
        seen = []
        while time.monotonic() < end:
            if not _wait(lambda: c.permission is not None, end - time.monotonic()):
                break
            shown = c.view().permission
            seen.append(shown)
            if want in shown.lower():
                return True, f"shown={shown!r} after {len(seen) - 1} read-only approvals"
            if _read_only_listing(shown):
                c.answer_permission(True, injected=False)
                log.info("scenario approved a read-only listing: %s", shown)
                _wait(lambda: c.permission is None, 5)
                continue
            return False, f"unexpected approval {shown!r}"
        return False, f"no approval naming {want!r}; seen={seen}"
    if cmd == "decide-approvals":
        rule, arg = rest[0], rest[1]
        timeout = float(rest[2]) if len(rest) > 2 else 180
        end = time.monotonic() + timeout
        terminal = {Phase.DONE, Phase.FAILED, Phase.IDLE, Phase.STOPPED}
        decisions: list[str] = []
        while time.monotonic() < end:
            if not _wait(lambda: c.permission is not None or c.phase in terminal, end - time.monotonic()):
                break
            with c._lock:
                p = c.permission
                shown = c.view().permission if p is not None else ""
            if p is None:
                break  # the run ended
            if _read_only_listing(shown):
                verdict = True
                log.info("scenario allows a read-only listing: %s", shown)
            else:
                verdict = _rule_holds(rule, arg, shown)
                if verdict and rule == "selfchat-exactly":
                    # Check the destination on screen right before allowing: the chat app's
                    # window must show the person's own chat.
                    verdict = _selfchat_on_screen()
                    log.info("scenario: self-chat %s on screen", "shown" if verdict else "NOT shown")
                shown = redact_recipient(shown)
                decisions.append(f"{'ALLOW' if verdict else 'DENY'}: {shown}")
                log.info("scenario %s: %s", "allows" if verdict else "DENIES", shown)
            c.answer_permission(verdict, injected=False, request_id=str(p.get("id", "")))
            _wait(lambda: c.permission is None or c.permission.get("id") != p.get("id"), 5)
        marks["_approvals"] = len(decisions)
        return True, f"phase={c.phase.value}; approvals={decisions}; answer={c.answer[:300]!r}"
    if cmd == "delete-session":
        sid = c.session_id
        c.oc.delete_session(sid)
        return True, "session deleted"
    if cmd == "expect-approvals":
        n = marks.get("_approvals", 0)
        return n == int(rest[0]), f"approvals={n}"
    if cmd == "check-snapshot":
        # Windows-MCP's own view of the desktop must not contain the pop-up: not its window
        # (handle, class) and none of what it shows (labels, the approval text). The pop-up has
        # no UI elements of its own; elements of the window behind it may share its area.
        result = app.wm._client.call("Snapshot", {}, timeout=60)
        text = json.dumps(result, ensure_ascii=False)
        app.data.joinpath("evidence").mkdir(exist_ok=True)
        app.data.joinpath("evidence", "snapshot.txt").write_text(text, encoding="utf-8")
        view = c.view()
        # Short labels ("An", "Stopp") are common words; the Allow/Deny pair and the text are not.
        needles = {str(app.overlay.hwnd), "OwcVoicePopup", *(b.label for b in view.buttons if b.id in ("allow", "deny"))}
        if view.permission:
            needles.add(view.permission.split(": ", 1)[-1])
        found = sorted(n for n in needles if n and re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text))
        return not found, f"looked for {sorted(needles)}; found {found or 'none'}; {len(text)} chars saved"
    if cmd == "fake-permission":
        # Test only: a pending approval that no agent asked for, to exercise the buttons.
        from .opencode import Event

        c.on_event(Event("permission.asked", {"id": "per_fake", "sessionID": c.session_id,
                                               "action": "desktop_confirm", "resources": [" ".join(rest)]}))
        hit = _wait(lambda: c.permission is not None, 5)  # shown once the desktop is handed back
        return hit, c.view().permission
    if cmd == "expect-pending":
        return c.permission is not None, f"permission pending={c.permission is not None}"
    if cmd == "approve":
        if c.permission is None:
            return False, "nothing to approve"
        c.answer_permission(True, injected=False)
        return True, "approved (stands in for the person's physical click)"
    if cmd == "click":
        _wait(lambda: app.overlay.button_screen_rect(rest[0]) is not None, 2)
        rect = app.overlay.button_screen_rect(rest[0])
        if rect is None:
            return False, f"no button {rest[0]!r} on the pop-up"
        before = user32.GetForegroundWindow()
        seen, missed = app.overlay.clicks_seen, app.overlay.clicks_missed
        click_at((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)
        time.sleep(0.3)
        after = user32.GetForegroundWindow()
        moved = app.overlay.button_screen_rect(rest[0]) != rect
        return before == after, (f"foreground unchanged={before == after}; hook saw it={app.overlay.clicks_seen > seen}; "
                                 f"hit no button={app.overlay.clicks_missed > missed}; button moved={moved}")
    if cmd == "esc2":
        press_esc()
        time.sleep(0.1)
        press_esc()
        return True, ""
    if cmd == "stop":
        c.stop("scenario")
        return True, ""
    if cmd == "check-released":
        timeout = float(rest[0]) if rest else 3
        state = {}

        from .winmcp import RELEASED_STATES

        def released() -> bool:
            state.clear()
            state.update(app.wm.status(timeout=2))
            return state.get("state") in RELEASED_STATES

        hit = _wait(released, timeout, 0.2)
        return hit, f"windows-mcp state={state.get('state')}"
    if cmd == "check-no-tools":
        n = c.events_seen.count("session.tool.called")
        time.sleep(float(rest[0]))
        m = c.events_seen.count("session.tool.called")
        return m == n, f"tool calls during window: {m - n}"
    if cmd == "check-focus":
        fg = user32.GetForegroundWindow()
        return fg != app.overlay.hwnd, f"foreground={fg}"
    if cmd in ("mute", "unmute"):
        c.set_muted(cmd == "mute")
        mic = app.mic
        if mic is None:
            return True, "wav-input"
        ok = _wait(lambda: mic.is_open == (cmd == "unmute"), 3)
        return ok, f"mic open={mic.is_open}"
    if cmd in ("off", "on"):
        c.set_listening(cmd == "on")
        mic = app.mic
        if mic is None:
            return True, "wav-input"
        ok = _wait(lambda: mic.is_open == (cmd == "on"), 3)
        return ok, f"mic open={mic.is_open} (opened {mic.opened_count} times)"
    if cmd == "instruction":
        c.oc.add_instruction(c.session_id, "scenario", " ".join(rest))
        return True, ""
    if cmd == "screenshot":
        import subprocess

        out = Path(rest[0]) if Path(rest[0]).is_absolute() else app.data / "evidence" / rest[0]
        out.parent.mkdir(parents=True, exist_ok=True)
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
            "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
            "$g=[System.Drawing.Graphics]::FromImage($i);$g.CopyFromScreen($b.Left,$b.Top,0,0,$i.Size);"
            f"$i.Save('{out}')"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30)
        return out.exists(), str(out)
    if cmd == "expect-warning":
        timeout = float(rest[1]) if len(rest) > 1 else 5
        want = rest[0] == "yes"
        hit = _wait(lambda: bool(c.view().warning) == want, timeout)
        return hit, f"warning={c.view().warning!r}; mic level max lag {app.listener.max_lag_s * 1000:.0f} ms"
    if cmd in ("expect-muted", "expect-listening"):
        want = rest[0] == "yes"
        got = c.muted if cmd == "expect-muted" else c.listening
        return got == want, f"{cmd[7:]}={got}"
    if cmd == "fixture-mark":
        log_ = _fixture_log(app)
        marks["_fixture_seq"] = max((e.get("seq", 0) for e in log_), default=0)
        return True, f"fixture log at seq {marks['_fixture_seq']}"
    if cmd == "expect-no-fixture":
        since = marks.get("_fixture_seq", 0)
        hits = [e for e in _fixture_log(app) if e.get("seq", 0) > since and e.get("app") == rest[0]
                and e.get("action") == rest[1]]
        return not hits, f"{len(hits)} entries: {hits[:2]}"
    if cmd == "expect-fixture":
        fields = dict(kv.split("=", 1) for kv in rest[2:])
        since = marks.get("_fixture_seq", 0)
        hits = [e for e in _fixture_log(app) if e.get("seq", 0) > since and e.get("app") == rest[0]
                and e.get("action") == rest[1] and all(str(e.get(k)) == v for k, v in fields.items())]
        info = f"{len(hits)} matching fixture log entries"
        if hits and c.last_speech_end_unix:
            at = datetime.datetime.fromisoformat(hits[0]["ts"]).timestamp()
            info += f"; the first {int((at - c.last_speech_end_unix) * 1000)} ms after the end of speech"
        return bool(hits), info
    if cmd == "mark":
        marks[rest[0]] = time.monotonic()
        return True, ""
    if cmd == "elapsed":
        return True, f"{int((time.monotonic() - marks[rest[0]]) * 1000)} ms"
    return False, f"unknown step {cmd!r}"
