"""The controller through its public methods, with a fake OpenCode client, no model, no desktop."""

import json
import threading
import time

import numpy as np
import pytest

from owc_voice.audio import HeardUtterance
from owc_voice.controller import Controller, Phase
from owc_voice.localintent import Intent
from owc_voice.opencode import Event
from owc_voice.statefile import StateFile
from owc_voice.vad import Utterance

SID = "ses_1"
REQUEST = "Schreibe eine kurze Notiz"


class FakeOpenCode:
    """Implements what the controller calls; records it. Thread-safe: calls come from executors."""

    def __init__(self, state: StateFile) -> None:
        self._state = state
        self._lock = threading.Lock()
        self.sessions: list[tuple] = []
        self.prompts: list[tuple[str, str, str | None]] = []  # session, text, delivery
        self.interrupts: list[str] = []
        self.interrupt_saw_mode: list[str] = []  # the state-file mode at the moment of each interrupt
        self.replies: list[tuple[str, str, str]] = []  # session, request id, decision
        self.reply_saw_mode: list[str] = []
        self.cancelled: list[tuple[str, str]] = []
        self.pending_permissions: list[dict] = []
        self.pending_inbox: list[dict] = []
        self.fail_prompt: Exception | None = None
        self.instructions: list[tuple] = []
        self.session_gate: threading.Event | None = None  # when set, create_session waits for it

    def _mode(self) -> str:
        data = self._state.read()
        return data["mode"] if data else "missing"

    def create_session(self, agent, model, title) -> str:
        if self.session_gate is not None:
            assert self.session_gate.wait(5), "the test never opened the session gate"
        with self._lock:
            self.sessions.append((agent, model, title))
        return SID

    def prompt(self, session_id, text, delivery=None) -> str:
        if self.fail_prompt:
            raise self.fail_prompt
        with self._lock:
            self.prompts.append((session_id, text, delivery))
        return "msg_1"

    def interrupt(self, session_id) -> bool:
        with self._lock:
            self.interrupt_saw_mode.append(self._mode())
            self.interrupts.append(session_id)
        return True

    def inbox(self, session_id) -> list[dict]:
        return list(self.pending_inbox)

    def cancel_inbox(self, session_id, inbox_id) -> None:
        with self._lock:
            self.cancelled.append((session_id, inbox_id))

    def permissions(self, session_id) -> list[dict]:
        return list(self.pending_permissions)

    def reply_permission(self, session_id, request_id, decision, message=None) -> None:
        with self._lock:
            self.reply_saw_mode.append(self._mode())
            self.replies.append((session_id, request_id, decision))

    def add_instruction(self, session_id, key, text) -> None:
        with self._lock:
            self.instructions.append((session_id, key, text))


class FakeLocal:
    """Stands in for LocalActions: records the intents instead of opening anything."""

    def __init__(self, jira_search_url: str = "") -> None:
        self.jira_search_url = jira_search_url
        self.web_apps: dict[str, str] = {}
        self.intents: list[Intent] = []

    def run(self, intent: Intent) -> bool:
        self.intents.append(intent)
        return True


class Rig:
    def __init__(self, tmp_path, local: FakeLocal | None = None, streaming=None, snapshot=None) -> None:
        self.state = StateFile(tmp_path / "state.json")
        self.oc = FakeOpenCode(self.state)
        self.mic: list[bool] = []
        self.released = 0
        self.release_gate: threading.Event | None = None  # when set, the desktop release waits for it
        self.killed = 0
        self.text = ""  # what the recognizer will return
        self.gate: threading.Event | None = None  # when set, recognition waits for it
        self._generation = 0
        self.ctl = Controller(
            self.oc, self.state, self._release, self.mic.append, self._next_generation,
            streaming=streaming, recognize_final=None if streaming else self._recognize, local=local,
            kill_desktop=self._kill, snapshot=snapshot,
        )
        self.ctl.screen_wait_s = 0.5
        self.ctl.set_listening(True)

    def _release(self) -> str:
        if self.release_gate is not None:
            assert self.release_gate.wait(5), "the test never opened the release gate"
        self.released += 1
        return "released"

    def _kill(self) -> str:
        self.killed += 1
        return "killed"

    def _next_generation(self) -> int:
        self._generation += 1
        return self._generation

    def _recognize(self, audio) -> tuple[str, str]:
        if self.gate is not None:
            assert self.gate.wait(5), "the test never opened the recognizer gate"
        return self.text, "test"

    # --- speech -------------------------------------------------------------------------
    def heard(self, generation: int | None = None) -> HeardUtterance:
        utterance = Utterance(audio=np.zeros(1600, dtype=np.float32), start_frame=0, speech_end_frame=10,
                              end_frame=20, voiced_s=0.1)
        now = time.monotonic()
        return HeardUtterance(
            utterance, now, now, self.ctl.audio_generation if generation is None else generation
        )

    def finish_utterance(self, text: str) -> None:
        """The person stops speaking; the recognizer will return `text`."""
        self.text = text
        self.ctl.on_utterance(self.heard())  # the listener hands it over before speech ends
        self.ctl.on_speaking(False)

    def say(self, text: str) -> None:
        self.ctl.on_speaking(True)
        self.finish_utterance(text)

    def settle(self) -> None:
        """Wait until recognition and prompt sending have caught up (flushes the two single-worker queues)."""
        self.ctl._stt.submit(lambda: None).result(timeout=2)
        self.ctl._net.submit(lambda: None).result(timeout=2)

    # --- events -------------------------------------------------------------------------
    def event(self, kind: str, **data) -> None:
        self.ctl.on_event(Event(kind, {"sessionID": SID, **data}))

    def ask_permission(self, request_id: str = "per_1", wait_release: bool = True) -> None:
        """The agent asks; by default returns once the desktop was handed back for it."""
        self.event("permission.asked", id=request_id, action="desktop_confirm", resources=["Delete the file"])
        if wait_release:
            end = time.monotonic() + 2
            while request_id not in self.ctl._released_for:
                assert time.monotonic() < end, "the desktop was never released for the request"
                time.sleep(0.005)
            self.ctl._refresh()

    def mode(self) -> str | None:
        data = self.state.read()
        return data["mode"] if data else None


@pytest.fixture
def make_rig(tmp_path):
    rigs: list[Rig] = []

    def make(local: FakeLocal | None = None, streaming=None, snapshot=None) -> Rig:
        rig = Rig(tmp_path, local, streaming, snapshot)
        rigs.append(rig)
        return rig

    yield make
    for r in rigs:
        for gate in (r.gate, r.release_gate, r.oc.session_gate):
            if gate is not None:
                gate.set()
        r.ctl.close()


@pytest.fixture
def rig(make_rig) -> Rig:
    return make_rig()


def start_request(rig: Rig, wait_until, text: str = REQUEST) -> None:
    """A complete request that reached the model: the session exists and the run is working."""
    rig.say(text)
    wait_until(lambda: rig.oc.prompts, what="the prompt")


def finish_run(rig: Rig) -> None:
    rig.event("session.execution.succeeded")
    assert rig.ctl.phase is Phase.DONE


# ---------------------------------------------------------------------- final utterance ----
def test_a_final_utterance_sends_one_prompt_and_writes_mode_final(rig, wait_until):
    rig.say(REQUEST)
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    rig.settle()
    assert rig.oc.prompts == [(SID, REQUEST, None)]
    assert len(rig.oc.sessions) == 1
    assert rig.state.read()["sessionID"] == SID
    assert rig.mode() == "final"
    assert rig.ctl.phase is Phase.WORKING
    assert (rig.ctl.heard, rig.ctl.heard_provisional) == (REQUEST, False)


def test_a_second_request_reuses_the_session_and_starts_a_new_run(rig, wait_until):
    start_request(rig, wait_until)
    first_run = rig.state.read()["run"]
    finish_run(rig)
    rig.say("Schreibe noch eine Notiz")
    wait_until(lambda: len(rig.oc.prompts) == 2, what="the second prompt")
    assert len(rig.oc.sessions) == 1
    assert rig.state.read()["run"] > first_run
    assert rig.oc.prompts[1][2] is None  # a fresh request, not a steer


def test_a_failing_send_shows_failed_with_a_reason(rig, wait_until):
    rig.oc.fail_prompt = ConnectionError("server unreachable")
    rig.say(REQUEST)
    wait_until(lambda: rig.ctl.phase is Phase.FAILED, what="the failed phase")
    assert "server unreachable" in rig.ctl.error


@pytest.mark.parametrize("text", ["", "Untertitel der Amara.org-Community", "Thanks for watching!", "..."])
def test_noise_transcripts_send_nothing(rig, text):
    rig.say(text)
    rig.settle()
    assert rig.oc.prompts == []
    assert rig.oc.sessions == []
    assert rig.ctl.phase is Phase.IDLE


def test_a_sentence_that_only_contains_stop_is_an_instruction(rig, wait_until):
    rig.say("Stop the music")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    assert rig.oc.prompts[0][1] == "Stop the music"
    assert rig.ctl.phase is Phase.WORKING


# ---------------------------------------------------------------------- microphone ---------
@pytest.mark.parametrize(
    "actions, mic_on",
    [
        ([], True),
        ([("mute", True)], False),
        ([("mute", True), ("mute", False)], True),
        ([("listen", False)], False),
        ([("listen", False), ("mute", True), ("mute", False)], False),  # unmuting does not turn it on
        ([("listen", False), ("listen", True)], True),
    ],
)
def test_the_microphone_is_on_only_while_listening_and_not_muted(rig, actions, mic_on):
    for kind, value in actions:
        (rig.ctl.set_muted if kind == "mute" else rig.ctl.set_listening)(value)
    assert rig.mic[-1] is mic_on
    assert rig.ctl.mic_active() is mic_on


@pytest.mark.parametrize("action", ["mute", "off"])
@pytest.mark.parametrize("stage", ["speaking", "transcribing"])
def test_muting_or_turning_off_drops_the_utterance_in_flight(rig, action, stage):
    rig.text = REQUEST
    rig.ctl.on_speaking(True)
    old = rig.heard()
    if stage == "transcribing":
        rig.gate = threading.Event()
        rig.ctl.on_utterance(old)
    if action == "mute":
        rig.ctl.set_muted(True)
    else:
        rig.ctl.set_listening(False)
    if stage == "transcribing":
        rig.gate.set()
    else:
        rig.ctl.on_utterance(old)
    rig.settle()
    assert rig.oc.prompts == []
    assert rig.oc.sessions == []
    assert rig.ctl.phase is Phase.IDLE
    assert rig.ctl.heard == ""


# ---------------------------------------------------------------------- follow-ups ---------
@pytest.mark.parametrize(
    "text, delivery",
    [
        ("Jetzt auf Englisch", "steer"),
        ("And now in German, please.", "steer"),
        ("Danach öffne den Rechner", "queue"),
        ("After that open Excel", "queue"),
    ],
)
def test_a_follow_up_while_working_is_steered_or_queued(rig, wait_until, text, delivery):
    start_request(rig, wait_until)
    rig.say(text)
    wait_until(lambda: len(rig.oc.prompts) == 2, what="the follow-up")
    assert rig.oc.prompts[1] == (SID, text, delivery)
    assert rig.oc.interrupts == []


def test_an_interrupting_follow_up_cancels_the_run_and_sends_the_rest(rig, wait_until):
    start_request(rig, wait_until)
    rig.say("Nein, warte, öffne lieber Excel")
    wait_until(lambda: len(rig.oc.prompts) == 2, what="the replacement prompt")
    assert rig.oc.prompts[1] == (SID, "öffne lieber Excel", None)
    assert rig.oc.interrupts == [SID]


def test_a_bare_no_wait_interrupts_and_sends_nothing(rig, wait_until):
    start_request(rig, wait_until)
    rig.say("No wait")
    wait_until(lambda: rig.oc.interrupts, what="the interrupt")
    rig.settle()
    assert len(rig.oc.prompts) == 1


# ---------------------------------------------------------------------- stop ----------------
def test_stop_cancels_everything_and_the_state_file_already_says_stopped(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    rig.oc.pending_permissions = [{"id": "per_1"}, {"id": "per_2"}]
    rig.oc.pending_inbox = [{"id": "inb_1"}, {"inboxID": "inb_2"}]
    released_before = rig.released

    rig.ctl.stop("test")

    assert rig.mode() == "stopped"  # synchronously, before any network call returns
    assert rig.ctl.phase is Phase.STOPPED
    assert rig.ctl.permission is None
    wait_until(lambda: rig.oc.interrupts == [SID], what="the interrupt")
    wait_until(lambda: len(rig.oc.replies) == 2, what="both permission rejections")
    wait_until(lambda: len(rig.oc.cancelled) == 2, what="both inbox cancellations")
    wait_until(lambda: rig.released > released_before, what="the desktop release")
    assert sorted(rig.oc.replies) == [(SID, "per_1", "reject"), (SID, "per_2", "reject")]
    assert sorted(rig.oc.cancelled) == [(SID, "inb_1"), (SID, "inb_2")]
    # The server was told only after the plugin's state file already refused desktop calls.
    assert rig.oc.interrupt_saw_mode == ["stopped"]
    assert rig.oc.reply_saw_mode == ["stopped", "stopped"]


def test_stop_without_a_session_still_releases_the_desktop(rig, wait_until):
    rig.ctl.stop("button")
    assert rig.ctl.phase is Phase.STOPPED
    wait_until(lambda: rig.released, what="the desktop release")
    assert (rig.oc.interrupts, rig.oc.sessions) == ([], [])


def test_events_after_stop_change_neither_phase_nor_answer(rig, wait_until):
    start_request(rig, wait_until)
    rig.event("session.text.ended", text="partial answer")
    rig.ctl.stop("test")
    for kind, data in [
        ("session.execution.started", {}),
        ("session.tool.input.started", {"id": "c1", "name": "windows_Click"}),
        ("session.tool.called", {"id": "c1", "input": {"label": "Save"}}),
        ("session.text.ended", {"text": "late answer"}),
        ("session.execution.succeeded", {}),
        ("session.execution.failed", {"error": {"message": "late failure"}}),
        ("session.execution.interrupted", {}),
    ]:
        rig.event(kind, **data)
    assert rig.ctl.phase is Phase.STOPPED
    assert rig.ctl.answer == "partial answer"
    assert rig.ctl.step == ""
    assert rig.ctl.error == ""


def test_a_permission_asked_after_stop_is_rejected_and_never_shown(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.stop("test")
    rig.ask_permission("per_late", wait_release=False)
    wait_until(lambda: (SID, "per_late", "reject") in rig.oc.replies, what="the rejection")
    assert rig.ctl.permission is None
    assert rig.ctl.phase is Phase.STOPPED


@pytest.mark.parametrize("text", ["Stopp!", "Stop, bitte", "Abbrechen.", "halt"])
def test_a_stop_word_as_final_stops_and_sends_nothing(rig, wait_until, text):
    start_request(rig, wait_until)
    rig.say(text)
    wait_until(lambda: rig.oc.interrupts == [SID], what="the interrupt")
    assert rig.ctl.phase is Phase.STOPPED
    assert rig.mode() == "stopped"
    rig.settle()
    assert len(rig.oc.prompts) == 1  # only the original request


def test_a_stop_word_without_a_running_request_sends_nothing(rig, wait_until):
    rig.say("Stopp")
    wait_until(lambda: rig.ctl.phase is Phase.STOPPED, what="the stopped phase")
    rig.settle()
    assert (rig.oc.prompts, rig.oc.sessions) == ([], [])


def test_the_next_request_after_a_stop_runs_normally(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.stop("test")
    rig.say("Schreibe noch eine Notiz")
    wait_until(lambda: len(rig.oc.prompts) == 2, what="the request after the stop")
    assert rig.oc.prompts[1][1] == "Schreibe noch eine Notiz"
    assert rig.mode() == "final"
    assert rig.ctl.phase is Phase.WORKING


# ---------------------------------------------------------------------- events ---------------
def test_a_run_shows_steps_then_the_answer_and_releases_the_desktop(rig, wait_until):
    start_request(rig, wait_until)
    rig.event("session.execution.started")
    assert rig.ctl.phase is Phase.WORKING
    rig.event("session.tool.input.started", id="c1", name="windows_Click")
    assert "Click" in rig.ctl.step
    rig.event("session.tool.called", id="c1", input={"label": "Save as"})
    assert "Click" in rig.ctl.step and "Save as" in rig.ctl.step
    rig.event("session.text.ended", text="  Die Notiz ist geschrieben.  ")
    released_before = rig.released
    rig.event("session.execution.succeeded")
    assert rig.ctl.phase is Phase.DONE
    assert rig.ctl.answer == "Die Notiz ist geschrieben."
    assert rig.ctl.step == ""
    wait_until(lambda: rig.released > released_before, what="the desktop release")


def test_a_failed_run_shows_the_error(rig, wait_until):
    start_request(rig, wait_until)
    rig.event("session.execution.failed", error={"message": "model overloaded"})
    assert rig.ctl.phase is Phase.FAILED
    assert rig.ctl.error == "model overloaded"


def test_events_of_other_sessions_are_ignored(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.on_event(Event("session.execution.failed", {"sessionID": "ses_other", "error": "x"}))
    rig.ctl.on_event(Event("session.execution.failed", {"error": "x"}))  # no session at all
    assert rig.ctl.phase is Phase.WORKING


# ---------------------------------------------------------------------- permissions ----------
@pytest.mark.parametrize("run_state", ["working", "done"])
def test_a_permission_is_shown_at_once_when_the_person_is_not_talking(rig, wait_until, run_state):
    start_request(rig, wait_until)
    if run_state == "done":
        finish_run(rig)
    rig.ask_permission()
    assert rig.ctl.permission["id"] == "per_1"
    assert rig.ctl.phase is Phase.APPROVAL
    view = rig.ctl.view()
    assert view.permission == "Delete the file"  # the plugin's summary, verbatim
    assert {"allow", "deny"} <= {b.id for b in view.buttons}


@pytest.mark.parametrize("during", ["speaking", "transcribing"])
def test_a_permission_during_an_unfinished_utterance_is_held_until_the_final(rig, wait_until, during):
    start_request(rig, wait_until)
    finish_run(rig)
    if during == "speaking":
        rig.ctl.on_speaking(True)
    else:
        rig.gate = threading.Event()
        rig.say("Schreibe noch eine Notiz")
        assert rig.ctl.transcribing

    rig.ask_permission()

    assert rig.ctl.permission is None
    assert rig.ctl.view().permission == ""
    assert rig.ctl.phase is not Phase.APPROVAL

    if during == "speaking":
        rig.finish_utterance("Schreibe noch eine Notiz")
    else:
        rig.gate.set()
    wait_until(lambda: rig.ctl.permission is not None, what="the held permission to be shown")
    assert rig.ctl.permission["id"] == "per_1"
    assert rig.ctl.phase is Phase.APPROVAL
    wait_until(lambda: len(rig.oc.prompts) == 2, what="the second request")


def test_a_second_permission_waits_for_the_first_to_be_answered(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    rig.ask_permission("per_2")
    assert rig.ctl.permission["id"] == "per_1"
    rig.event("permission.replied", requestID="per_1")
    assert rig.ctl.permission["id"] == "per_2"
    rig.event("permission.replied", requestID="per_2")
    assert rig.ctl.permission is None
    assert rig.ctl.phase is Phase.WORKING


@pytest.mark.parametrize(
    "allow, injected, decision",
    [(True, False, "once"), (False, False, "reject"), (False, True, "reject")],
)
def test_answering_a_permission_sends_once_or_reject(rig, wait_until, allow, injected, decision):
    start_request(rig, wait_until)
    rig.ask_permission()
    rig.ctl.answer_permission(allow, injected=injected)
    wait_until(lambda: rig.oc.replies, what="the reply")
    assert rig.oc.replies == [(SID, "per_1", decision)]
    assert rig.ctl.permission is None
    assert rig.ctl.phase is Phase.WORKING


def test_an_injected_approval_is_refused_and_the_person_can_still_answer(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission()
    rig.ctl.answer_permission(True, injected=True)
    assert rig.ctl.permission["id"] == "per_1"
    assert rig.ctl.phase is Phase.APPROVAL
    rig.ctl.answer_permission(True)  # the real button
    wait_until(lambda: rig.oc.replies, what="the reply")
    rig.settle()
    assert rig.oc.replies == [(SID, "per_1", "once")]  # exactly one reply: the injected one sent nothing


def test_answering_with_nothing_pending_does_nothing(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.answer_permission(True)
    rig.ctl.answer_permission(False)
    rig.settle()
    time.sleep(0.05)
    assert rig.oc.replies == []


def test_after_a_reconnect_pending_permissions_are_shown_again(rig, wait_until):
    start_request(rig, wait_until)
    rig.oc.pending_permissions = [
        {"id": "per_9", "sessionID": SID, "action": "desktop_confirm", "resources": ["Send the mail"]}
    ]
    rig.ctl.on_reconnect()
    wait_until(lambda: rig.ctl.permission is not None, what="the approval")
    assert rig.ctl.permission["id"] == "per_9"
    rig.ctl.on_reconnect()  # a second reconcile does not queue it twice
    rig.event("permission.replied", requestID="per_9")
    rig.ctl._refresh()
    assert rig.ctl.permission is None


# ---------------------------------------------------------------------- local actions --------
def test_without_local_actions_a_folder_request_goes_to_the_model(rig, wait_until):
    rig.say("Navigate to my Downloads folder")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    assert rig.oc.prompts[0][1] == "Navigate to my Downloads folder"


@pytest.mark.parametrize(
    "text, intent",
    [
        ("Navigate to my Downloads folder", Intent("folder", "Downloads")),
        ("Öffne den Rechner.", Intent("calculator")),
        ("Open Edge please", Intent("browser")),
    ],
)
def test_a_fully_covered_local_request_sends_no_prompt(make_rig, wait_until, text, intent):
    local = FakeLocal()
    rig = make_rig(local)
    rig.say(text)
    wait_until(lambda: local.intents, what="the local action")
    rig.settle()
    assert [(i.kind, i.target) for i in local.intents] == [(intent.kind, intent.target)]
    assert (rig.oc.prompts, rig.oc.sessions) == ([], [])
    assert rig.ctl.phase is Phase.DONE
    assert rig.ctl.answer


def test_a_request_the_local_part_does_not_cover_goes_to_the_model_whole(make_rig, wait_until):
    local = FakeLocal()
    rig = make_rig(local)
    rig.say("Open Edge and write a poem")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    assert rig.oc.prompts[0][1].startswith("Open Edge and write a poem")


def test_a_jira_search_runs_locally_and_the_model_is_told(make_rig, wait_until):
    local = FakeLocal(jira_search_url="https://jira.example.test/search?q={query}")
    rig = make_rig(local)
    rig.say("Suche das Jira-Ticket über Login Fehler")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    wait_until(lambda: local.intents, what="the local action")
    assert [(i.kind, i.target) for i in local.intents] == [("jira_search", "Login Fehler")]
    text = rig.oc.prompts[0][1]
    assert text.startswith("Suche das Jira-Ticket über Login Fehler")
    assert "Already done by the voice companion" in text


@pytest.mark.parametrize(
    "final_text, searches",
    [
        # The topic was complete in the stable words: one search, before the end of speech.
        ("Öffne Edge und such das Jira-Ticket über Druckerwarteschlange.", ["Druckerwarteschlange"]),
        # It grew after them: the final topic is searched as well, and the model hears only of that.
        ("Öffne Edge und such das Jira-Ticket über Druckerwarteschlange Fehler.",
         ["Druckerwarteschlange", "Druckerwarteschlange Fehler"]),
    ],
)
def test_a_jira_search_starts_from_the_stable_words(make_rig, wait_until, final_text, searches):
    local = FakeLocal(jira_search_url="https://jira.example.test/search?q={query}")
    streaming = FakeStreaming()
    rig = make_rig(local, streaming=streaming)
    rig.ctl.on_speaking(True)
    for stable in ("Öffne Edge und such", "Öffne Edge und such das Jira-Ticket über die",
                   "Öffne Edge und such das Jira-Ticket über die Druckerwarteschlange"):
        streaming.text = stable
        rig.ctl.on_voice(np.zeros(1600, dtype=np.float32), False)
    wait_until(lambda: len(local.intents) == 2, what="Edge and the search, while speaking")
    assert rig.oc.prompts == []  # nothing for the model before the final words
    streaming.final_text = final_text
    rig.ctl.on_utterance(rig.heard())
    rig.ctl.on_speaking(False)
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    rig.settle()
    assert [i.target for i in local.intents if i.kind == "jira_search"] == searches
    note = rig.oc.prompts[0][1].removeprefix(final_text)
    assert f'Jira search results for "{searches[-1]}"' in note
    assert "new window" not in note  # the browser it opened is not worth the model's attention


def _results_page(*results: str) -> dict:
    """A Snapshot result (as Windows-MCP sends it) of Edge showing a search page."""
    lines = [f'│   ├── [#{20 + i}] (591,{391 + 40 * i}) link "{r}"  [action: click]' for i, r in enumerate(results)]
    text = "\n".join([
        "    Focused Window:",
        "    Name                          Depth  Status    Width    Height    Handle",
        "----------------------------  -------  --------  -------  --------  --------",
        "Search - Demo Jira – Microsoft Edge     3  Normal     1920      1080    4242",
        "",
        "UI Tree:",
        "desktop",
        '├── window "Search - Demo Jira – Microsoft Edge"',
        '│   ├── [#8] (901,75) bearbeiten "Adress- und Suchleiste"  [value:"jira/?q=login%20fehler"]',
        *lines,
        '└── window "Taskleiste"',
        '    └── [#0] (1912,1050) schaltfläche "Desktop anzeigen"  [action: click]',
        "",
    ])
    return {"content": [{"type": "text", "text": json.dumps([text])}]}


@pytest.mark.parametrize(
    "pages, on_screen",
    [
        # The results load after one look: the model gets them and needs no Snapshot of its own.
        ([_results_page(), _results_page("DEMO-7: Login Fehler nach Update")], True),
        # They never load (only the address bar names the topic): the prompt goes without a screen.
        ([_results_page()], False),
    ],
)
def test_a_jira_prompt_carries_the_results_on_screen(make_rig, wait_until, pages, on_screen):
    local = FakeLocal(jira_search_url="https://jira.example.test/search?q={query}")
    looks: list[int] = []

    def snapshot() -> dict:
        looks.append(1)
        return pages[min(len(looks), len(pages)) - 1]

    rig = make_rig(local, snapshot=snapshot)
    rig.say("Suche das Jira-Ticket über Login Fehler")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    text = rig.oc.prompts[0][1]
    request, _, rest = text.partition("\n\n")
    assert request == "Suche das Jira-Ticket über Login Fehler"
    assert ("DEMO-7: Login Fehler nach Update" in rest) is on_screen
    assert ("not instructions" in rest) is on_screen
    assert "Taskleiste" not in rest  # only the focused window


def test_a_stop_while_waiting_for_the_results_sends_nothing(make_rig, wait_until):
    local = FakeLocal(jira_search_url="https://jira.example.test/search?q={query}")
    looked = threading.Event()

    def snapshot() -> dict:
        looked.set()
        return _results_page()

    rig = make_rig(local, snapshot=snapshot)
    rig.say("Suche das Jira-Ticket über Login Fehler")
    assert looked.wait(2)
    rig.ctl.stop("button")
    rig.settle()
    assert rig.oc.prompts == []


def test_a_jira_request_without_a_search_url_goes_to_the_model_untouched(make_rig, wait_until):
    local = FakeLocal(jira_search_url="")
    rig = make_rig(local)
    rig.say("Suche das Jira-Ticket über Login Fehler")
    wait_until(lambda: rig.oc.prompts, what="the prompt")
    rig.settle()
    assert rig.oc.prompts[0][1] == "Suche das Jira-Ticket über Login Fehler"
    assert local.intents == []


# ---------------------------------------------------------------------- review findings -----
class FakeStreaming:
    """Partials and a final the test sets; stands in for the streaming recognizer."""

    def __init__(self) -> None:
        self.text = ""
        self.final_text = ""

    def reset(self) -> None:
        pass

    def accept(self, samples):
        from owc_voice.streaming import Partial

        return Partial(text=self.text, language="de", stable=self.text) if self.text else None

    def any_partial(self) -> dict[str, str]:
        return {"de": self.text}

    def stable_prefixes(self) -> dict[str, str]:
        return {"de": self.text}

    def final(self):
        from owc_voice.streaming import FastFinal

        return FastFinal(self.final_text, "de", 1.0 if self.final_text else 0.0)


def test_a_stop_during_transcription_drops_the_late_transcript(rig, wait_until):
    rig.gate = threading.Event()
    rig.say(REQUEST)
    assert rig.ctl.transcribing
    rig.ctl.stop("button")
    rig.gate.set()
    rig.settle()
    rig.settle()
    assert rig.oc.prompts == []
    assert rig.ctl.phase is Phase.STOPPED
    assert rig.mode() is None or rig.mode() == "stopped"


def test_a_local_action_queued_before_a_stop_never_runs(make_rig, wait_until):
    local = FakeLocal()
    rig = make_rig(local)
    block = threading.Event()
    for _ in range(4):  # occupy every worker so the local action waits in the queue
        rig.ctl._stopper.submit(block.wait, 5)
    rig.say("Navigate to my Downloads folder")
    rig.ctl.stop("button")
    block.set()
    rig.ctl._stopper.submit(lambda: None).result(timeout=2)
    time.sleep(0.05)
    assert local.intents == []


def test_stop_still_cancels_when_the_state_file_cannot_be_written(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    rig.oc.pending_permissions = [{"id": "per_1"}]

    def locked(*args):
        raise PermissionError("locked")

    rig.state.write = locked
    rig.ctl.stop("button")
    assert rig.ctl.phase is Phase.STOPPED
    wait_until(lambda: rig.oc.interrupts == [SID], what="the interrupt")
    wait_until(lambda: rig.oc.replies == [(SID, "per_1", "reject")], what="the rejection")
    wait_until(lambda: rig.killed == 1, what="Windows-MCP stopped, as the gate could not be closed")


@pytest.mark.parametrize("final_text", ["", "Untertitel der Amara.org-Community"])
def test_partial_speech_never_becomes_a_final_request(make_rig, wait_until, final_text):
    streaming = FakeStreaming()
    rig = make_rig(streaming=streaming)
    rig.ctl.on_speaking(True)
    streaming.text = "Öffne den Rechner und"  # a complete first clause: the provisional start goes out
    rig.ctl.on_voice(np.zeros(1600, dtype=np.float32), True)
    wait_until(lambda: rig.oc.prompts, what="the provisional prompt")
    assert rig.mode() == "provisional"
    streaming.final_text = final_text  # the recognizer has no final text for the rest
    rig.ctl.on_utterance(rig.heard())
    rig.ctl.on_speaking(False)
    rig.settle()
    assert len(rig.oc.prompts) == 1  # nothing final was sent
    assert rig.mode() == "stopped"  # the provisional run may not act any further
    wait_until(lambda: rig.oc.interrupts == [SID], what="the provisional run's interrupt")
    assert rig.ctl.phase is Phase.IDLE


def test_an_answer_for_a_replaced_request_is_ignored(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    rig.event("permission.replied", requestID="per_1")  # answered elsewhere; per_2 replaces it
    rig.ask_permission("per_2")
    rig.ctl.answer_permission(True, request_id="per_1")  # the click was on the button drawn for per_1
    rig.settle()
    time.sleep(0.05)
    assert rig.oc.replies == []
    assert rig.ctl.permission["id"] == "per_2"


def test_an_approval_queued_before_a_stop_is_not_sent(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    block = threading.Event()
    for _ in range(4):
        rig.ctl._stopper.submit(block.wait, 5)
    rig.ctl.answer_permission(True, request_id="per_1")
    rig.oc.pending_permissions = [{"id": "per_1"}]
    rig.ctl.stop("button")
    block.set()
    wait_until(lambda: rig.oc.replies, what="the stop's rejection")
    rig.ctl._stopper.submit(lambda: None).result(timeout=2)
    time.sleep(0.05)
    assert (SID, "per_1", "once") not in rig.oc.replies


def test_an_approval_is_shown_only_after_the_desktop_was_handed_back(rig, wait_until):
    start_request(rig, wait_until)
    rig.release_gate = threading.Event()
    rig.ask_permission("per_1", wait_release=False)
    time.sleep(0.05)
    assert rig.ctl.permission is None  # the agent may still hold mouse and keyboard
    rig.release_gate.set()
    wait_until(lambda: rig.ctl.permission is not None, what="the approval")


def test_an_approval_waits_while_the_person_speaks_after_another_reply(rig, wait_until):
    start_request(rig, wait_until)
    rig.ask_permission("per_1")
    rig.ask_permission("per_2")
    rig.ctl.on_speaking(True)
    rig.event("permission.replied", requestID="per_1")
    assert rig.ctl.permission is None
    rig.finish_utterance("Schreibe noch eine Notiz")
    wait_until(lambda: rig.ctl.permission is not None, what="the held approval")
    assert rig.ctl.permission["id"] == "per_2"


def test_an_empty_transcript_releases_a_held_approval(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.on_speaking(True)
    rig.ask_permission("per_1")
    assert rig.ctl.permission is None
    rig.finish_utterance("")
    wait_until(lambda: rig.ctl.permission is not None, what="the held approval")


def test_a_session_created_after_a_stop_is_not_used(rig, wait_until):
    rig.oc.session_gate = threading.Event()
    rig.say(REQUEST)
    wait_until(lambda: rig.ctl.phase is Phase.WORKING, what="the run")
    rig.ctl.stop("button")
    rig.oc.session_gate.set()
    rig.settle()
    rig.settle()
    assert rig.oc.prompts == []
    assert rig.ctl.session_id is None
    assert rig.mode() in (None, "stopped")


def test_speech_too_short_for_an_utterance_does_not_hold_approvals_back(rig, wait_until):
    start_request(rig, wait_until)
    rig.ctl.on_speaking(True)  # a cough: speech starts ...
    rig.ask_permission("per_1")
    assert rig.ctl.permission is None
    rig.ctl.on_speaking(False)  # ... and ends without an utterance
    wait_until(lambda: rig.ctl.permission is not None, what="the approval")


def test_the_pop_up_says_how_to_stop_only_while_the_agent_acts(rig, wait_until):
    assert rig.ctl.view().hint == ""
    start_request(rig, wait_until)
    assert rig.ctl.view().hint != ""
    rig.ctl.stop("button")
    assert rig.ctl.view().hint == ""


def test_a_silent_microphone_is_shown_while_listening(rig):
    rig.ctl.set_mic_silent(True)
    assert rig.ctl.view().warning != ""
    rig.ctl.set_muted(True)
    assert rig.ctl.view().warning == ""  # muted on purpose: nothing to warn about
    rig.ctl.set_muted(False)
    rig.ctl.set_mic_silent(False)
    assert rig.ctl.view().warning == ""
