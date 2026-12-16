"""Utterances, runs and cancellation: the companion's state machine.

Threads that call in: the VAD thread (partials, utterances), the SSE thread (OpenCode
events), the main thread (pop-up buttons, hotkey, Esc twice) and the recognition worker.
All state lives under one lock; network calls run on worker threads, never under it.
The stop path never waits for the model or for any other queue.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from . import localintent, screen, textrules
from .config import ModelRef
from .i18n import T
from .opencode import Event, OpenCodeClient
from .overlay import Button, View
from .statefile import Mode, StateFile

log = logging.getLogger(__name__)
metrics_log = logging.getLogger("owc_voice.metrics")


class Phase(Enum):
    IDLE = "idle"
    STARTING = "starting"  # provisional request sent, waiting for the rest
    WORKING = "working"
    APPROVAL = "approval"
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass
class Metrics:
    """Timestamps (time.monotonic) of one request, for the latency report."""

    speech_start: float = 0.0
    speech_end: float = 0.0
    endpoint: float = 0.0
    transcript: float = 0.0
    early_prompt: float = 0.0
    local_action: float = 0.0
    final_prompt: float = 0.0
    first_tool: float = 0.0
    source: str = ""
    text: str = ""

    def report(self) -> dict:
        def ms(a: float, b: float) -> int | None:
            return int((b - a) * 1000) if a and b else None

        return {
            "text": self.text,
            "final_source": self.source,
            "speech_end_to_transcript_ms": ms(self.speech_end, self.transcript),
            "endpoint_to_transcript_ms": ms(self.endpoint, self.transcript),
            "speech_end_to_first_tool_ms": ms(self.speech_end, self.first_tool),
            "speech_start_to_early_prompt_ms": ms(self.speech_start, self.early_prompt),
            "speech_start_to_local_action_ms": ms(self.speech_start, self.local_action),
            "local_action_before_speech_end_ms": (
                int((self.speech_end - self.local_action) * 1000) if self.local_action and self.speech_end else None
            ),
            "first_tool_before_speech_end_ms": (
                int((self.speech_end - self.first_tool) * 1000) if self.first_tool and self.speech_end else None
            ),
        }


@dataclass
class _Utterance:
    """The utterance being spoken right now."""

    generation: int
    started: float
    stop_epoch: int = 0  # Controller._stop_epoch when it began; a Stop since then drops it
    early_text: str = ""  # provisional text already sent, if any
    consumed: bool = False  # a stop word ended it; drop the final text
    partial: str = ""
    local: list = field(default_factory=list)  # localintent.Intent already carried out
    search: localintent.Intent | None = None  # the Jira search open for the final request
    metrics: Metrics = field(default_factory=Metrics)


class Controller:
    def __init__(
        self,
        oc: OpenCodeClient,
        statefile: StateFile,
        release_desktop: Callable[[], str],
        set_mic: Callable[[bool], None],
        new_audio_generation: Callable[[], int],
        streaming,  # StreamingRecognizer | None
        recognize_final: Callable[[np.ndarray], tuple[str, str]] | None,
        agent: str = "desktop",
        model: ModelRef | None = None,
        fast_final_confidence: float = 0.9,
        early_start: bool = True,
        session_idle_s: float = 900,
        log_transcripts: bool = True,
        local: localintent.LocalActions | None = None,
        kill_desktop: Callable[[], object] = lambda: None,
        revive_desktop: Callable[[], object] = lambda: None,
        snapshot: Callable[[], dict] | None = None,
    ) -> None:
        self.local = local
        self._snapshot = snapshot  # Windows-MCP Snapshot, to show the model a search's results
        self.screen_wait_s = 3.0  # how long a search's results may take to load
        self._kill_desktop = kill_desktop  # last resort when the stopped state cannot be written
        self._revive_desktop = revive_desktop  # undoes it before the next request
        self.oc = oc
        self.statefile = statefile
        self._release_desktop = release_desktop
        self._set_mic = set_mic
        self._new_audio_generation = new_audio_generation
        self._streaming = streaming
        self._recognize_final = recognize_final
        self.agent = agent
        self.model = model
        self.fast_final_confidence = fast_final_confidence
        self.early_start = early_start
        self.session_idle_s = session_idle_s
        self.log_transcripts = log_transcripts
        self.on_view: Callable[[View], None] = lambda v: None
        self.lag_ms: Callable[[], float] = lambda: 0.0
        self._lock = threading.RLock()
        self._net = ThreadPoolExecutor(max_workers=1, thread_name_prefix="owc-prompt")  # keeps prompt order
        self._stopper = ThreadPoolExecutor(max_workers=4, thread_name_prefix="owc-stop")
        self._stt = ThreadPoolExecutor(max_workers=1, thread_name_prefix="owc-stt")
        # Microphone
        self.listening = False
        self.muted = False
        self.audio_generation = 0
        self.speaking = False
        self.transcribing = False
        self.mic_silent = False  # the open microphone delivers digital silence
        # Agent
        self.session_id: str | None = None
        self.run = 0
        self.phase = Phase.IDLE
        self.step = ""
        self.answer = ""
        self.error = ""
        self.heard = ""
        self.heard_provisional = False
        self.permission: dict | None = None
        self._held_permissions: list[dict] = []
        self._released_for: set[str] = set()  # requests the desktop was handed back for
        self._mode = Mode.FINAL
        self._stop_epoch = 0  # counts Stops; work queued before one is dropped
        self._run_cancelled = False  # the current run was stopped: its late events change nothing
        self._context_notes: list[str] = []  # local actions the model has not heard about
        self._tool_names: dict[str, str] = {}
        self._tool_started: dict[str, float] = {}
        self.tokens = {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0}
        self._text_parts: dict[str, list[str]] = {}
        self._last_activity = 0.0
        self._utt: _Utterance | None = None
        self._pending_metrics: Metrics | None = None
        self.metrics: list[dict] = []
        self.events_seen: list[str] = []
        self.tool_calls: list[str] = []  # names, in order (for tests and logs)
        self.stop_log: list[dict] = []
        self.last_speech_end_unix = 0.0

    # ------------------------------------------------------------------ view -----------
    def view(self) -> View:
        with self._lock:
            if not self.listening:
                mic, mic_color = T("off"), "grey"
            elif self.muted:
                mic, mic_color = T("muted"), "amber"
            elif self.speaking:
                mic, mic_color = T("hearing"), "blue"
            elif self.transcribing:
                mic, mic_color = T("transcribing"), "blue"
            else:
                mic, mic_color = T("listening"), "green"
            agent, color = {
                Phase.IDLE: (T("ready"), "dim"),
                Phase.STARTING: (T("starting"), "blue"),
                Phase.WORKING: (T("acting"), "blue"),
                Phase.APPROVAL: (T("approval"), "amber"),
                Phase.DONE: (T("done"), "green"),
                Phase.FAILED: (T("failed"), "red"),
                Phase.STOPPED: (T("stopped"), "red"),
            }[self.phase]
            if self.phase in (Phase.WORKING, Phase.STARTING) and self.step:
                detail = self.step
            elif self.phase is Phase.FAILED:
                detail = self.error
            else:
                detail = self.answer
            buttons = []
            if self.permission is not None:
                pid = str(self.permission.get("id", ""))
                buttons += [Button("allow", T("allow"), "primary", pid), Button("deny", T("deny"), ref=pid)]
            buttons += [
                Button("unmute", T("unmute")) if self.muted else Button("mute", T("mute")),
                Button("turn_off", T("turn_off")) if self.listening else Button("turn_on", T("turn_on")),
                Button("stop", T("stop"), "danger"),
            ]
            return View(
                mic=mic, mic_color=mic_color, agent=agent, agent_color=color, heard=self.heard,
                heard_provisional=self.heard_provisional, detail=detail,
                permission=self._permission_text(self.permission) if self.permission else "",
                # While the agent acts, Windows-MCP swallows physical clicks: say how to stop.
                hint=T("stop_hint") if self.phase in (Phase.STARTING, Phase.WORKING) else "",
                warning=T("mic_silent") if self.mic_silent and self.listening and not self.muted else "",
                buttons=tuple(buttons),
            )

    def _refresh(self) -> None:
        with self._lock:
            self._release_held_permissions()
            view = self.view()
        self.on_view(view)

    @staticmethod
    def _permission_text(p: dict) -> str:
        resources = p.get("resources") or []
        action = p.get("action", "")
        if action == "desktop_confirm" and resources:
            return "; ".join(resources)  # the plugin's summary, verbatim
        return f"{action}: " + "; ".join(resources) if resources else action

    # ------------------------------------------------------------------ microphone -----
    def set_listening(self, on: bool) -> None:
        with self._lock:
            if self.listening == on:
                return
            self.listening = on
            self._drop_audio()
        self._apply_mic()

    def toggle_listening(self) -> None:
        self.set_listening(not self.listening)

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            if self.muted == muted:
                return
            self.muted = muted
            self._drop_audio()
        self._apply_mic()

    def _drop_audio(self) -> None:
        """Forget anything heard but not yet acted on (mute, off)."""
        self.audio_generation = self._new_audio_generation()
        self.speaking = False
        self._utt = None
        if self.heard_provisional:
            self.heard = ""
            self.heard_provisional = False

    def _apply_mic(self) -> None:
        with self._lock:
            want = self.listening and not self.muted
        self._set_mic(want)
        log.info("microphone %s", "on" if want else "off")
        self._refresh()

    def run_active(self) -> bool:
        with self._lock:
            return self.phase in (Phase.STARTING, Phase.WORKING, Phase.APPROVAL)

    def set_mic_silent(self, silent: bool) -> None:
        with self._lock:
            if self.mic_silent == silent:
                return
            self.mic_silent = silent
        log.warning("the microphone delivers silence") if silent else log.info("the microphone hears sound again")
        self._refresh()

    def mic_active(self) -> bool:
        with self._lock:
            return self.listening and not self.muted

    # ------------------------------------------------------------------ speech ---------
    def on_speaking(self, speaking: bool) -> None:
        with self._lock:
            self.speaking = speaking
            if speaking:
                self._utt = _Utterance(self.audio_generation, time.monotonic(), self._stop_epoch)
                self._utt.metrics.speech_start = time.monotonic()
            else:
                # The listener hands over an utterance before speech ends; one still here was
                # too short to be one, and nothing waits for it.
                self._utt = None
        self._refresh()

    def on_voice(self, samples: np.ndarray, started: bool) -> None:
        """Audio of the utterance in progress (VAD thread)."""
        if self._streaming is None:
            return
        if started:
            self._streaming.reset()
        partial = self._streaming.accept(samples)
        for lang, text in self._streaming.any_partial().items():
            if text and textrules.is_stop_command(text) and len(textrules.words(text)) <= 2:
                with self._lock:
                    utt = self._utt
                    if utt is None or utt.consumed:
                        return
                    utt.consumed = True
                log.info("stop word heard (%s partial): %r; listener lag %.0f ms", lang, text, self.lag_ms())
                self.stop("voice")
                return
        if partial is None:
            return
        with self._lock:
            utt = self._utt
            if utt is None or utt.consumed or utt.generation != self.audio_generation or not self.mic_active():
                return
            utt.partial = partial.text
            self.heard = partial.text
            self.heard_provisional = True
            early = None
            idle = self.phase not in (Phase.WORKING, Phase.APPROVAL, Phase.STARTING)
            # Local actions from the stable words: an opener at the start ("Öffne Edge"), and
            # a Jira search once its topic is stable, even after an opener of this utterance.
            if self.local is not None and not utt.early_text and (idle or utt.local):
                intent = None
                for stable in self._streaming.stable_prefixes().values():
                    if not utt.local:
                        intent = intent or localintent.parse_prefix(stable, self.local.web_apps)
                    if self.local.jira_search_url and not any(i.kind == "jira_search" for i in utt.local):
                        intent = intent or localintent.parse_jira(stable)
                if intent is not None:
                    if not utt.local:
                        utt.metrics.local_action = time.monotonic()
                        self._begin_run(Mode.PROVISIONAL)
                        self.phase = Phase.STARTING
                        self.answer = ""
                    utt.local.append(intent)
                    self.step = intent.describe()
                    log.info("local action from stable partial %r: %s",
                             partial.stable if self.log_transcripts else "…", intent.kind)
                    self._run_local(intent)
            if self.early_start and not utt.early_text and not utt.local and idle:
                early = textrules.early_start_text(partial.stable)
            if early:
                utt.early_text = early
                utt.metrics.early_prompt = time.monotonic()
                if not self._begin_run(Mode.PROVISIONAL):
                    utt.early_text = ""  # without the provisional gate on disk, wait for the final text
                    early = None
            if early:
                self.phase = Phase.STARTING
                self.step = ""
                self.answer = ""
                self._pending_metrics = utt.metrics
                log.info("early start from stable partial: %r", early)
                self._send(textrules.provisional_prompt(early), None)
        self._refresh()

    def on_utterance(self, heard) -> None:
        """An utterance ended (VAD thread). `heard` is audio.HeardUtterance."""
        with self._lock:
            utt = self._utt
            self._utt = None
            if utt is None or utt.generation != heard.generation or heard.generation != self.audio_generation:
                return
            if utt.consumed:
                return
            if not self.mic_active():
                return  # muted or turned off while speaking: nothing heard is acted on
            utt.metrics.speech_end = heard.speech_end_time
            # Wall clock, to time what other programs log (the demo fixtures' log).
            self.last_speech_end_unix = time.time() - (time.monotonic() - heard.speech_end_time)
            utt.metrics.endpoint = heard.endpoint_time
            self.transcribing = True  # until _final: approvals wait for the final text
        self._refresh()
        fast = None
        if self._streaming is not None:
            try:
                fast = self._streaming.final()
            except Exception:
                log.exception("streaming final failed")
        use_fast = fast is not None and fast.text and (fast.confidence >= self.fast_final_confidence or self._recognize_final is None)
        if use_fast:
            assert fast is not None
            self._final(utt, fast.text, f"vosk-{fast.language}:{fast.confidence:.2f}")
            return
        if fast is not None and fast.text and textrules.is_stop_command(fast.text):
            self._final(utt, fast.text, "vosk-stop")
            return
        if self._recognize_final is None:
            self._final(utt, "", "none")
            return

        def job() -> None:
            try:
                text, source = self._recognize_final(heard.utterance.audio)
            except Exception:
                log.exception("speech recognition failed")
                text, source = "", "error"
            self._final(utt, text, source)

        self._stt.submit(job)

    def _final(self, utt: _Utterance, text: str, source: str) -> None:
        now = time.monotonic()
        with self._lock:
            self.transcribing = False
            if (utt.generation != self.audio_generation or utt.consumed or not self.mic_active()
                    or utt.stop_epoch != self._stop_epoch):
                self._refresh()
                return
            m = utt.metrics
            m.transcript = now
            m.source = source
            m.text = text if self.log_transcripts else ""
            log.info("heard (%s, %d ms after speech end, lag %.0f ms): %r", source, int((now - m.speech_end) * 1000), self.lag_ms(),
                     text if self.log_transcripts else "…")
            if textrules.is_stop_command(text):
                self._refresh()
                self.stop("voice")
                return
            if textrules.is_noise(text):
                if self.heard_provisional:
                    self.heard, self.heard_provisional = "", False
                if utt.early_text:
                    # Partial speech never becomes a final request: no final text, no run.
                    log.info("no final text; cancelling the provisional start")
                    self._refresh()
                    self.stop("no-final-text", Phase.IDLE)
                    return
                if utt.local:
                    self._set_mode(Mode.FINAL)
                    self._context_notes.append(utt.local[0].context())
                    self.phase, self.step, self.answer = Phase.DONE, "", utt.local[0].describe()
                self._refresh()
                return
            self.heard, self.heard_provisional = text, False
            done_note = self._local_at_final(utt, text)
            if done_note is None:
                self._refresh()
                return  # the companion did all of it; no model needed
            if self._context_notes:
                earlier = "; ".join(self._context_notes)
                self._context_notes.clear()
                text = f"{text}\n\n(Earlier, without you, the voice companion {earlier}.)"
            if done_note:
                text = f"{text}\n\n(Already done by the voice companion: {done_note}. Continue from the current screen.)"
            if utt.early_text and self.session_id and not self._run_cancelled:
                # The provisional start already runs; the full request steers it.
                self._set_mode(Mode.FINAL)
                m.final_prompt = now
                self._send(textrules.final_after_provisional_prompt(text), "steer")
            elif utt.local:
                # The opener ran locally during speech; the model gets the whole request.
                self._set_mode(Mode.FINAL)
                self.phase = Phase.WORKING
                self._pending_metrics = m
                m.final_prompt = now
                self._send(text, None, utt.search)
            elif self.phase in (Phase.WORKING, Phase.APPROVAL, Phase.STARTING) and self.session_id:
                follow = textrules.classify_follow_up(text)
                log.info("follow-up while working: %s", follow.delivery.value)
                m.final_prompt = now
                if follow.delivery is textrules.Delivery.INTERRUPT:
                    sid = self.session_id
                    self._net.submit(self._safe, "interrupt", lambda: self.oc.interrupt(sid))
                    if follow.text:
                        self._begin_run(Mode.FINAL)
                        self.phase = Phase.WORKING
                        self._pending_metrics = m
                        self._send(follow.text, None)
                else:
                    self._set_mode(Mode.FINAL)
                    self._send(text, follow.delivery.value)
            else:
                self._begin_run(Mode.FINAL)
                self.phase = Phase.WORKING
                self.step = ""
                self.answer = ""
                self._pending_metrics = m
                m.final_prompt = now
                self._send(text, None, utt.search)
        self._refresh()

    def _local_at_final(self, utt: _Utterance, text: str) -> str | None:
        """Carry out local intents of a final request. None = nothing left for the model;
        otherwise a note of what was done ("" if nothing)."""
        if self.local is None or self.phase in (Phase.WORKING, Phase.APPROVAL):
            return ""
        done = list(utt.local)
        if not done:
            intent = localintent.parse_prefix(text, self.local.web_apps)
            if intent is not None and localintent.is_fully_covered(text, intent, self.local.web_apps):
                utt.metrics.local_action = time.monotonic()
                self._run_local(intent)
                done.append(intent)
        if done and localintent.is_fully_covered(text, done[0], self.local.web_apps):
            self._begin_run(Mode.FINAL) if not utt.local else self._set_mode(Mode.FINAL)
            self._context_notes.append(done[0].context())  # the model hears about it next time
            if utt.early_text and self.session_id:
                sid = self.session_id  # a provisional model run is no longer needed
                self._net.submit(self._safe, "interrupt", lambda: self.oc.interrupt(sid))
            self.phase = Phase.DONE
            self.step = ""
            self.answer = done[0].describe()
            m = utt.metrics
            report = m.report()
            self.metrics.append(report)
            metrics_log.info(json.dumps(report, ensure_ascii=False))
            return None
        jira = localintent.parse_jira(text)
        if jira is not None and self.local.jira_search_url:
            early = next((i for i in done if i.kind == "jira_search"), None)
            if early is None or not localintent.same_search(early, jira):
                # Not searched yet, or the topic grew after the stable words ("backup job"):
                # search the final topic; its tab comes to the front.
                if not utt.metrics.local_action:
                    utt.metrics.local_action = time.monotonic()
                self._run_local(jira)
                done = [i for i in done if i is not early] + [jira]
            utt.search = next(i for i in done if i.kind == "jira_search")
            # The search opened Edge anyway: the model hears only about the results page.
            done = [i for i in done if i.kind != "browser"]
        return "; ".join(i.context() for i in done)

    # ------------------------------------------------------------------ runs -----------
    def _session_usable(self) -> bool:
        return bool(self.session_id) and (
            self.session_idle_s <= 0 or time.monotonic() - self._last_activity < self.session_idle_s
        )

    def _write_state(self, mode: Mode) -> bool:
        """Tell the plugin how far this run may go. False if the file could not be written."""
        if not self.session_id:
            return True
        try:
            self.statefile.write(self.session_id, self.run, mode)
            return True
        except Exception as e:
            log.error("could not write the state file (%s): %s", mode.value, e)
            return False

    def _begin_run(self, mode: Mode) -> bool:
        self.run += 1
        self._run_cancelled = False
        self._tool_names.clear()
        self._text_parts.clear()
        self.error = ""
        self._mode = mode
        return self._write_state(mode)

    def _set_mode(self, mode: Mode) -> bool:
        self._mode = mode
        return self._write_state(mode)

    def _run_local(self, intent: localintent.Intent) -> None:
        """Carry out a local action on a worker, unless a Stop comes first."""
        epoch = self._stop_epoch
        local = self.local
        assert local is not None

        def go() -> None:
            with self._lock:
                if self._stop_epoch != epoch:
                    log.info("local action dropped after stop: %s", intent.kind)
                    return
            local.run(intent)

        self._stopper.submit(self._safe, "local", go)

    def _send(self, text: str, delivery: str | None, search: localintent.Intent | None = None) -> None:
        """Prompt the model on the network worker. With `search`, its results page goes along
        once it has loaded (the model then needs no Snapshot); without it if it does not load."""
        run = self.run
        mode = self._mode

        def current() -> bool:
            return self.run == run and not self._run_cancelled

        def go() -> None:
            with self._lock:
                if not current():
                    return  # stopped or superseded before it left
                sid = self.session_id if self._session_usable() else None
            if sid is None:
                new = self.oc.create_session(self.agent, self.model, "Voice")
                with self._lock:
                    if not current():
                        log.info("session %s created after a stop; not used", new)
                        return  # the stopped session keeps its gate in the state file
                    self.session_id = sid = new
                log.info("new session %s", sid)
            with self._lock:
                if not current():
                    return
                self._last_activity = time.monotonic()
                if self.statefile.session_id != sid or self.statefile.run != run:
                    if not self._write_state(mode):
                        raise RuntimeError("state file not writable")
            self._revive_desktop()
            prompt = text
            if search is not None and self._snapshot is not None:
                t0 = time.monotonic()
                window = screen.wait_for_results(self._snapshot, search.target, current, self.screen_wait_s)
                ms = int((time.monotonic() - t0) * 1000)
                if window is not None:
                    prompt = f"{text}\n\n{screen.prompt_block(window)}"
                    log.info("screen added to the prompt after %d ms (%d characters)", ms, len(prompt) - len(text))
                else:
                    log.info("no results on screen after %d ms; the prompt goes without the screen", ms)
            with self._lock:
                if not current():
                    return
            self.oc.prompt(sid, prompt, delivery)

        self._net.submit(self._safe, "prompt", go)

    def _safe(self, what: str, fn: Callable[[], object]) -> None:
        try:
            fn()
        except Exception as e:
            log.warning("%s failed: %s", what, e)
            with self._lock:
                if what == "prompt" and not self._run_cancelled:
                    self.phase = Phase.FAILED
                    self.error = f"{T('send_failed')}: {e}"
            self._refresh()

    # ------------------------------------------------------------------ stop -----------
    def stop(self, reason: str, phase: Phase = Phase.STOPPED) -> None:
        """Cancel everything at once, without waiting for the model.

        Also cancels a provisional start that never got its final text (phase IDLE then).
        """
        t0 = time.monotonic()
        with self._lock:
            sid = self.session_id
            run = self.run
            self.phase = phase
            self.step = ""
            self.permission = None
            self._held_permissions.clear()
            self._pending_metrics = None
            self._stop_epoch += 1
            self._run_cancelled = True
            if self._utt is not None:
                self._utt.consumed = True
            self._mode = Mode.STOPPED
        log.info("STOP (%s) run %d", reason, run)
        record: dict = {"reason": reason, "run": run, "t0": t0}
        self.stop_log.append(record)

        def timed(name: str, fn: Callable[[], object]) -> None:
            try:
                result = fn()
                record[name] = {"ms": int((time.monotonic() - t0) * 1000), "result": str(result)[:80]}
            except Exception as e:
                record[name] = {"ms": int((time.monotonic() - t0) * 1000), "error": str(e)[:120]}
            log.info("stop step %s: %s", name, record[name])

        if sid:
            try:
                self.statefile.write(sid, run, Mode.STOPPED)  # the plugin refuses desktop calls from here on
            except Exception as e:
                # The gate cannot be closed: take the desktop tools away instead. The rest of
                # the cancellation goes out regardless.
                log.error("could not write the stopped state (%s); stopping Windows-MCP", e)
                record["statefile"] = {"error": str(e)[:120]}
                self._stopper.submit(timed, "kill_desktop", self._kill_desktop)
        self._stopper.submit(timed, "release_desktop", self._release_desktop)
        if sid:
            self._stopper.submit(timed, "interrupt", lambda: self.oc.interrupt(sid))
            self._stopper.submit(timed, "reject_permissions", lambda: self._reject_all(sid))
            self._stopper.submit(timed, "cancel_inbox", lambda: self._cancel_inbox(sid))
        self._refresh()

    def _reject_all(self, sid: str) -> int:
        n = 0
        for p in self.oc.permissions(sid):
            self.oc.reply_permission(sid, p["id"], "reject", "Stopped by the person.")
            n += 1
        return n

    def _cancel_inbox(self, sid: str) -> int:
        n = 0
        for item in self.oc.inbox(sid):
            if (iid := item.get("id") or item.get("inboxID")):
                self.oc.cancel_inbox(sid, iid)
                n += 1
        return n

    # ------------------------------------------------------------------ approval -------
    def answer_permission(self, allow: bool, injected: bool = False, request_id: str | None = None) -> None:
        """The person's answer to the request shown (`request_id`: the one the button was drawn for)."""
        with self._lock:
            p = self.permission
            sid = self.session_id
            if p is None or sid is None:
                return
            if request_id is not None and p.get("id") != request_id:
                log.warning("ignored an answer to request %s: %s is shown now", request_id, p.get("id"))
                return
            if allow and injected:
                log.warning("refusing an injected approval")
                return
            self.permission = None
            if self.phase is Phase.APPROVAL:
                self.phase = Phase.WORKING
            epoch = self._stop_epoch
        log.info("permission %s: %s", "allowed once" if allow else "denied", p.get("resources") if self.log_transcripts else "…")

        def reply() -> None:
            with self._lock:
                still = self._stop_epoch == epoch
            if allow and not still:
                log.info("approval dropped: stopped before it was sent")
                return  # the stop path rejects it
            self.oc.reply_permission(sid, p["id"], "once" if allow else "reject")

        self._stopper.submit(self._safe, "permission", reply)
        self._refresh()

    def _release_held_permissions(self) -> None:
        """Show the next held approval once it may be shown (lock held): never during speech or
        transcription, never for a provisional request, and only after the desktop was handed back."""
        if (self.permission is not None or self._run_cancelled or self.speaking or self.transcribing
                or self._utt is not None or self._mode is Mode.PROVISIONAL):
            return
        for i, p in enumerate(self._held_permissions):
            if p.get("id") in self._released_for:
                self.permission = self._held_permissions.pop(i)
                self.phase = Phase.APPROVAL
                log.info("approval shown: %s", self._permission_text(self.permission) if self.log_transcripts else "…")
                return

    def _release_for(self, pid: str) -> None:
        try:
            self._release_desktop()
        except Exception as e:
            log.warning("release before an approval failed: %s", e)
        with self._lock:
            self._released_for.add(pid)
        self._refresh()

    # ------------------------------------------------------------------ events ---------
    def on_event(self, ev: Event) -> None:
        with self._lock:
            sid = self.session_id
        if ev.session_id is None or ev.session_id != sid:
            return
        kind = ev.type
        d = ev.data
        with self._lock:
            self.events_seen.append(kind)
            stopped = self._run_cancelled
            if kind == "permission.asked":
                pid = str(d.get("id", ""))
                if stopped:
                    self._stopper.submit(self._safe, "permission", lambda: self.oc.reply_permission(sid, pid, "reject", "Stopped by the person."))
                    return
                if (self.permission or {}).get("id") == pid or any(p.get("id") == pid for p in self._held_permissions):
                    return  # already known (reconcile after a reconnect)
                # Shown once the desktop is handed back and the request is final (see _release_held_permissions).
                self._held_permissions.append(d)
                self._stopper.submit(self._release_for, pid)
            elif kind == "permission.replied":
                rid = d.get("requestID")
                if self.permission and self.permission.get("id") == rid:
                    self.permission = None
                    if self.phase is Phase.APPROVAL:
                        self.phase = Phase.WORKING
                self._held_permissions = [p for p in self._held_permissions if p.get("id") != rid]
            elif stopped:
                if kind in ("session.execution.interrupted", "session.execution.failed", "session.execution.succeeded"):
                    log.info("run ended after stop: %s", kind)
                return  # late events from a stopped run change nothing
            elif kind == "session.execution.started":
                if self.phase is not Phase.STARTING:
                    self.phase = Phase.WORKING
            elif kind == "session.tool.input.started":
                name = str(d.get("name", ""))
                self._tool_names[d.get("id", "")] = name
                self.step = T("step") + ": " + _short_tool(name)
            elif kind == "session.tool.called":
                name = self._tool_names.get(d.get("id", ""), "")
                self.tool_calls.append(_short_tool(name))
                self.step = T("step") + ": " + _describe_call(name, d.get("input") or {})
                self._tool_started[d.get("id", "")] = time.monotonic()
                log.info("tool call %s", _describe_call(name, d.get("input") or {}) if self.log_transcripts else name)
                if self._pending_metrics is not None and not self._pending_metrics.first_tool:
                    self._pending_metrics.first_tool = time.monotonic()
                    report = self._pending_metrics.report()
                    self.metrics.append(report)
                    metrics_log.info(json.dumps(report, ensure_ascii=False))
                    self._pending_metrics = None
            elif kind in ("session.tool.success", "session.tool.failed"):
                started = self._tool_started.pop(d.get("id", ""), None)
                name = self._tool_names.get(d.get("id", ""), "")
                failed = kind.endswith("failed")
                # Why it failed (a gate refusal names files or people): only with transcripts logged.
                why = f": {_error_text(d) if self.log_transcripts else '…'}" if failed else ""
                log.info("tool %s %s in %d ms%s", name, "FAILED" if failed else "ok",
                         int((time.monotonic() - started) * 1000) if started else -1, why)
                return
            elif kind == "session.usage.updated":
                tokens = d.get("tokens") or {}
                self.tokens["input"] += int(tokens.get("input") or 0)
                self.tokens["output"] += int(tokens.get("output") or 0)
                self.tokens["reasoning"] += int(tokens.get("reasoning") or 0)
                self.tokens["cache_read"] += int((tokens.get("cache") or {}).get("read") or 0)
                log.info("usage step: input %s, cache read %s, output %s, reasoning %s",
                         tokens.get("input"), (tokens.get("cache") or {}).get("read"), tokens.get("output"),
                         tokens.get("reasoning"))
                return
            elif kind == "session.text.delta":
                self._text_parts.setdefault(d.get("assistantMessageID", ""), []).append(str(d.get("delta", "")))
            elif kind == "session.text.ended":
                text = str(d.get("text", "")).strip()
                if text:
                    self.answer = text
            elif kind == "session.execution.succeeded":
                self.phase = Phase.DONE
                self.step = ""
                self._stopper.submit(self._safe, "release", self._release_desktop)
            elif kind in ("session.execution.failed", "session.step.failed"):
                if kind == "session.execution.failed":
                    self.phase = Phase.FAILED
                    self._stopper.submit(self._safe, "release", self._release_desktop)
                self.error = _error_text(d)
            elif kind == "session.execution.interrupted":
                if self.phase is not Phase.STARTING:
                    self.phase = Phase.IDLE
                self._stopper.submit(self._safe, "release", self._release_desktop)
            else:
                return
        self._refresh()

    def on_reconnect(self) -> None:
        """The event stream came back; events are live-only, so re-read pending approvals."""
        with self._lock:
            sid = self.session_id
        if not sid:
            return
        try:
            for p in self.oc.permissions(sid):
                self.on_event(Event("permission.asked", p))
        except Exception as e:
            log.warning("reconcile after reconnect failed: %s", e)

    def close(self) -> None:
        self._net.shutdown(wait=False, cancel_futures=True)
        self._stt.shutdown(wait=False, cancel_futures=True)
        self._stopper.shutdown(wait=True)


def _short_tool(name: str) -> str:
    return name.split("_", 1)[1] if name.startswith("windows_") else name


def _describe_call(name: str, args: dict) -> str:
    tool = _short_tool(name)
    shown = []
    for key in ("name", "text", "keys", "shortcut", "label", "loc", "url", "query", "mode", "path"):
        if key in args and args[key] not in (None, ""):
            value = args[key]
            value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            shown.append(f"{value[:60]}")
    return f"{tool} {' '.join(shown)}".strip()


def _error_text(d: dict) -> str:
    err = d.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("data", {}).get("message") or err)[:200]
    return str(err or d.get("message") or "")[:200]
