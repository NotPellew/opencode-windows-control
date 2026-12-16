"""owc-voice: talk to your Windows desktop. Lifecycle, wiring and the command line."""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import i18n
from .config import ModelRef, Settings, local_dir
from .i18n import T
from .overlay import Button, Overlay, View
from .procs import Job, own_process_name

log = logging.getLogger("owc_voice")


def _setup_logging(log_dir: Path, verbose: bool) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "owc-voice.log"
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(threadName)-12s %(name)s: %(message)s", "%H:%M:%S")
    file = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    file.setFormatter(fmt)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = [file, console]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for noisy in ("httpx", "httpcore", "faster_whisper", "urllib3", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path


def _args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="owc-voice", description="Talk to your Windows desktop through OpenCode.")
    p.add_argument("--config", type=Path, help="settings file (default: %%APPDATA%%\\owc-voice\\config.toml)")
    p.add_argument("--model", help='OpenCode model, "provider/model" or "provider/model#variant" (default: '
                   f'{Settings.model}; "" = OpenCode\'s default model)')
    p.add_argument("--language", choices=["auto", "de", "en"])
    p.add_argument("--hotkey", help='toggle hotkey, e.g. "ctrl+alt+space"')
    p.add_argument("--no-whisper", action="store_true", help="use only the streaming recognizer (fastest)")
    p.add_argument("--remote-stream-url", help="opt-in streaming recognizer websocket; audio leaves this PC")
    p.add_argument("--whisper-model", help="faster-whisper model for unsure final transcripts (default small)")
    p.add_argument("--wav-input", action="store_true",
                   help="test input: never open the microphone; speech comes from WAV files in a scenario")
    p.add_argument("--scenario", type=Path, help="run a test scenario file (implies nothing else)")
    p.add_argument("--report", type=Path, help="write metrics and the scenario result here (JSON)")
    p.add_argument("--accept-injected-esc", action="store_true", help="test only: let synthetic Esc presses stop")
    p.add_argument("--web-app", action="append", default=[], metavar="NAME=URL",
                   help='a web page "open NAME" opens at once, e.g. chat=http://127.0.0.1:8770/chat/')
    p.add_argument("--browser-arg", action="append", default=[], help="extra Microsoft Edge argument, e.g. --inprivate")
    p.add_argument("--jira-search-url", help="Jira search URL with {query}, e.g. https://issues.apache.org/jira/issues/?jql=text~%%22{query}%%22")
    p.add_argument("--plugin-path", help="desktop plugin entry file (default: the plugin in this repository)")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args(argv)


def _windows_mcp_config(settings: Settings, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Written by owc-voice for its own Windows-MCP instance.\n"
        "[control]\n"
        f"consent_countdown_seconds = {int(settings.windows_mcp_consent_seconds)}\n"
        f"idle_timeout_seconds = {float(settings.windows_mcp_idle_seconds)}\n"
        f'policy = "{settings.windows_mcp_policy}"\n',
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    args = _args(argv)
    settings = Settings.load(args.config)
    if args.model is not None:
        settings.model = args.model
    if args.language:
        settings.language = args.language
    if args.hotkey:
        settings.hotkey = args.hotkey
    if args.no_whisper:
        settings.use_whisper = False
    if args.whisper_model:
        settings.whisper_model = args.whisper_model
    if args.remote_stream_url:
        settings.remote_stream_url = args.remote_stream_url
    if args.plugin_path:
        settings.plugin_path = args.plugin_path
    data = local_dir()
    log_path = _setup_logging(data / "logs", args.verbose)
    i18n.set_language(settings.ui_language)
    log.info("owc-voice starting; log file %s", log_path)

    app = App(settings, args, data)
    overlay = Overlay(
        on_button=app.on_button, on_hotkey=app.on_hotkey, on_double_esc=app.on_double_esc,
        hotkey=settings.hotkey, accept_injected_esc=args.accept_injected_esc,
    )
    app.overlay = overlay
    overlay.update(View(mic=T("off"), agent=T("starting_servers"), agent_color="blue",
                        buttons=(Button("stop", T("stop"), "danger"),)))
    threading.Thread(target=app.start, name="owc-start", daemon=True).start()
    try:
        overlay.run()
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()
    return app.exit_code


class App:
    def __init__(self, settings: Settings, args: argparse.Namespace, data: Path) -> None:
        self.settings = settings
        self.args = args
        self.data = data
        self.overlay: Overlay | None = None
        self.controller = None
        self.job = Job()
        self.wm = None
        self.server = None
        self.oc = None
        self.mic = None
        self.listener = None
        self.feeder = None
        self.exit_code = 0
        self._mic_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="owc-mic")
        self.ready = threading.Event()
        self._stopping = threading.Event()  # set at shutdown; ends background loops

    # --- startup ------------------------------------------------------------------------
    def start(self) -> None:
        try:
            self._start()
        except Exception as e:
            log.exception("startup failed")
            self.exit_code = 1
            if self.overlay:
                self.overlay.update(View(mic=T("off"), agent=T("failed"), agent_color="red", detail=str(e)[:300],
                                         buttons=(Button("quit", "Quit", "danger"),)))

    def _snapshotter(self):
        """Snapshot through a client of its own, so the takeover watcher and releases never wait for it.
        Only where Snapshot does not take the desktop (not under the "strict" control policy)."""
        if self.wm is None or self.settings.windows_mcp_policy == "strict":
            return None
        client = self.wm.watcher()
        return lambda: client.call("Snapshot", {"use_vision": False}, timeout=5)

    def _start(self) -> None:
        from .audio import Listener, Microphone, SilenceWatch, WavFeeder
        from .controller import Controller
        from .localintent import LocalActions
        from .opencode import OpenCodeClient, OpenCodeServer, default_plugin_path
        from .speech import LocalWhisper, RemoteTranscriber
        from .statefile import StateFile
        from .streaming import StreamingRecognizer, ensure_model
        from .winmcp import WindowsMcp

        s = self.settings
        t0 = time.monotonic()
        workspace = self.data / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        jira = self.args.jira_search_url or s.extra.get("jira_search_url", "")
        if s.opencode_url:
            oc = OpenCodeClient(s.opencode_url, None, workspace)
            release = lambda: "not managed"  # noqa: E731
        else:
            self.wm = WindowsMcp(
                self.job, own_process_name(), log_dir=self.data / "logs",
                config_path=_windows_mcp_config(s, self.data / "windows-mcp.toml"),
            )
            self.wm.start()
            self.server = OpenCodeServer(
                self.job, workspace, Path(s.plugin_path) if s.plugin_path else default_plugin_path(),
                self.wm.url, self.wm.key, log_dir=self.data / "logs", extra_config=s.opencode_config,
                searches={"Jira": jira} if jira else None, inprivate=s.inprivate,
            )
            self.server.start()
            oc = OpenCodeClient(self.server.url, self.server.password, workspace)
            release = self.wm.release
        self.oc = oc
        # The first request for the workspace loads its plugins; the agent appears shortly after.
        deadline = time.monotonic() + 60
        while True:
            try:
                agent = oc.agent(s.agent)
                break
            except Exception as e:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"OpenCode has no '{s.agent}' agent: is the desktop plugin loading? ({e})") from e
                time.sleep(0.5)
        log.info("agent %s present", agent.get("id"))
        while time.monotonic() < deadline:
            states = {m["name"]: m["status"].get("status") for m in oc.mcp()}
            if states.get("windows") == "connected":
                break
            if states.get("windows") == "failed":
                raise RuntimeError(f"Windows-MCP failed in OpenCode: {oc.mcp()}")
            time.sleep(0.5)
        model = s.model_ref()
        if model is None:
            d = oc.default_model()
            model = ModelRef(d["providerID"], d["id"])
        log.info("model %s; servers up in %.1f s", model, time.monotonic() - t0)

        languages = ["de", "en"] if s.language == "auto" else [s.language]
        models_dir = self.data / "models"
        paths = {lang: ensure_model(lang, models_dir, log.info) for lang in languages}
        streaming = StreamingRecognizer(paths, languages)
        recognize = None
        if s.remote_stream_url:
            from .remote_asr import RemoteStreamingRecognizer
            from .streaming import HybridStreaming

            streaming = HybridStreaming(streaming, RemoteStreamingRecognizer(s.remote_stream_url, phrases=s.remote_phrases))
            s.use_whisper = False  # the remote recognizer gives the final text
            s.fast_final_confidence = 0.0
            log.info("streaming recognition: remote with local fallback")
        if s.remote_stt_url:
            import os

            remote = RemoteTranscriber(s.remote_stt_url, os.environ.get(s.remote_stt_key_env), s.remote_stt_model,
                                       None if s.language == "auto" else s.language)
            recognize = lambda audio: ((r := remote.transcribe(audio)).text, f"remote:{r.seconds:.1f}s")  # noqa: E731
        elif s.use_whisper and not s.remote_stream_url:
            whisper = LocalWhisper(s.whisper_model, None if s.language == "auto" else s.language, s.whisper_threads)
            recognize = lambda audio: ((r := whisper.transcribe(audio)).text, f"whisper-{r.language}:{r.seconds:.1f}s")  # noqa: E731

        browser_args = list(self.args.browser_arg or s.extra.get("browser_args", []))
        if s.inprivate and "--inprivate" not in browser_args:
            browser_args.append("--inprivate")
        local = LocalActions(browser_args=browser_args,
                             jira_search_url=jira, notes_dir=self.data / "notes",
                             browser_home=s.extra.get("browser_home", ""),
                             web_apps={**s.extra.get("web_apps", {}),
                                       **dict(a.split("=", 1) for a in self.args.web_app)})
        c = Controller(
            oc, StateFile(), release, self._set_mic, self._new_generation, streaming, recognize,
            agent=s.agent, model=model, fast_final_confidence=s.fast_final_confidence, early_start=s.early_start,
            session_idle_s=s.session_idle_minutes * 60, log_transcripts=s.log_transcripts, local=local,
            kill_desktop=self.wm.kill if self.wm else (lambda: None),
            revive_desktop=self.wm.revive if self.wm else (lambda: None),
            snapshot=self._snapshotter(),
        )
        self.controller = c
        c.on_view = self.overlay.update if self.overlay else (lambda v: None)
        on_level = lambda dbfs: None  # noqa: E731
        if not self.args.wav_input:
            silence = SilenceWatch()
            on_level = lambda dbfs: c.set_mic_silent(silence.observe(dbfs, time.monotonic()))  # noqa: E731
        self.listener = Listener(on_utterance=c.on_utterance, on_speaking=c.on_speaking, on_voice=c.on_voice,
                                 on_level=on_level)
        c.lag_ms = lambda: self.listener.lag_s * 1000
        if self.args.wav_input:
            self.feeder = WavFeeder(self.listener)
        else:
            device = s.input_device
            self.mic = Microphone(self.listener, int(device) if device.isdigit() else (device or None))
        oc.listen(c.on_event, c.on_reconnect)
        if not oc.connected.wait(15):
            log.warning("event stream not connected yet")
        # Prewarm: the session exists before the first request.
        sid = oc.create_session(s.agent, model, "Voice")
        with c._lock:
            c.session_id = sid
            c._last_activity = time.monotonic()
        log.info("ready in %.1f s (session %s)", time.monotonic() - t0, sid)
        c.set_listening(s.start_listening)
        c._refresh()
        self.ready.set()
        if self.wm is not None:
            threading.Thread(target=self._watch_takeover, name="owc-takeover", daemon=True).start()
        if self.args.scenario:
            from .scenario import run_scenario

            threading.Thread(target=self._run_scenario, args=(run_scenario,), name="owc-scenario", daemon=True).start()

    def _watch_takeover(self) -> None:
        """Stop the run when the person takes the desktop back (see takeover.py)."""
        from .takeover import TakeoverWatch

        watch, client = TakeoverWatch(), self.wm.watcher()
        c = self.controller
        while not self._stopping.is_set():
            if not c.run_active():
                watch.reset()
            else:
                try:
                    state = client.call("ControlStatus", {}, timeout=0.5).get("state")
                except Exception:
                    state = None
                    client = self.wm.watcher()  # Windows-MCP may have been restarted
                if watch.observe(state):
                    log.info("the person took the desktop back (%s): stopping the run", state)
                    c.stop("takeover")
                    watch.reset()
            self._stopping.wait(0.15)

    def _run_scenario(self, run_scenario) -> None:
        try:
            result = run_scenario(self, self.args.scenario)
        except Exception as e:  # a broken scenario file ends the run instead of leaving the app up
            log.exception("scenario failed")
            result = {"ok": False, "error": str(e)}
        if self.args.report:
            self.args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        self.exit_code = 0 if result.get("ok") else 2
        if self.overlay:
            self.overlay.close()

    def _new_generation(self) -> int:
        if self.listener is None:
            return 0
        self.listener.new_generation()
        return self.listener.generation

    def _set_mic(self, on: bool) -> None:
        if self.mic is None:
            return

        def apply() -> None:
            try:
                self.mic.open() if on else self.mic.close()
            except Exception as e:
                log.error("microphone: %s", e)

        self._mic_exec.submit(apply)

    # --- pop-up callbacks (main thread) -------------------------------------------------
    def on_button(self, button: Button, injected: bool) -> None:
        c = self.controller
        log.info("button %s%s", button.id, " (injected)" if injected else "")
        if c is None:
            return
        if injected and button.id in ("allow", "unmute", "turn_on"):
            # Only a person may approve or open the microphone; the agent's clicks are injected.
            log.warning("ignored an injected click on %s", button.id)
            return
        if button.id == "stop":
            c.stop("button")
        elif button.id in ("mute", "unmute"):
            c.set_muted(button.id == "mute")
        elif button.id in ("turn_off", "turn_on"):
            c.set_listening(button.id == "turn_on")
        elif button.id in ("allow", "deny"):
            c.answer_permission(button.id == "allow", injected, request_id=button.ref)

    def on_hotkey(self) -> None:
        if self.controller is not None:
            self.controller.toggle_listening()

    def on_double_esc(self) -> None:
        if self.controller is not None:
            self.controller.stop("esc")

    # --- shutdown -----------------------------------------------------------------------
    def shutdown(self) -> None:
        log.info("shutting down")
        self._stopping.set()
        c = self.controller
        if c is not None:
            if c.phase.value in ("working", "starting", "approval"):
                c.stop("exit")
                time.sleep(0.5)
            c.close()
        if self.mic is not None:
            self.mic.close()
        if self.listener is not None:
            self.listener.close()
        if self.oc is not None:
            self.oc.close()
        if self.server is not None:
            self.server.stop()
        if self.wm is not None:
            self.wm.stop()
