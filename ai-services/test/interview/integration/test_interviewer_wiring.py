"""Integration tests for agent wiring (requires livekit-agents installed).

These exercise the seam between our domain prompt and the LiveKit Agent object,
without a live room or audio.
"""

import asyncio
import json
import time
from types import SimpleNamespace

from livekit import rtc
from livekit.agents.stt import SpeechEventType
from livekit.agents.voice.room_io import RoomOptions

from app.agents.interview.workflow import build_interviewer_agent
from app.agents.interview.agent import (
    HRVoiceSidecar,
    QuestionEngineDriver,
    _build_driver,
    _build_turn_handling,
    _run_pacing,
    _start_options,
    _wire_end_control,
    _wire_hr_control,
    _wire_proctoring,
    _wire_transcript,
)
from app.agents.interview.domain.pacing import PacingSignal
from app.agents.interview.domain.plan_models import (
    InterviewPlan,
    PlanPhase,
    PlanQuestion,
)
from app.agents.interview.domain.prompts import build_system_prompt
from app.agents.interview.domain.question_engine import (
    WRAP_UP_INSTRUCTIONS,
    QuestionEngine,
)
from app.agents.interview.domain.session_config import SessionConfig
from app.agents.interview.domain.transcript_log import TranscriptLog


class _Packet:
    """A data_received packet fake.

    ``identity`` (P12): the publishing participant's identity — None (the
    default) reads as a server-SDK relay (rtc.DataPacket.participant is None
    when the backend publishes via the server API), a string reads as a room
    participant (e.g. "candidate-iv" or "hr-iv"). The sender-trust checks in
    the agent read it via ``getattr`` chains, so absent attributes also read
    as a server sender — which keeps every pre-P12 packet construction valid.
    """

    def __init__(self, payload: dict, identity: str | None = None) -> None:
        self.data = json.dumps(payload).encode()
        self.participant = (
            SimpleNamespace(identity=identity) if identity is not None else None
        )


class _ItemEvent:
    """A conversation_item_added event fake (role + text_content)."""

    def __init__(self, role: str, content: str) -> None:
        self.item = SimpleNamespace(role=role, text_content=content)


class _SpeechHandle:
    def __init__(
        self, calls: list[str], gate: asyncio.Event | None = None
    ) -> None:
        self._calls = calls
        self._gate = gate

    async def wait_for_playout(self) -> None:
        self._calls.append("wait_for_playout")
        if self._gate is not None:
            # Hold the playout open (a reminder mid-speech) until released.
            await self._gate.wait()


class _FakeSession:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.handlers: dict[str, list] = {}
        # When set, every say() handle blocks on it — used to freeze a
        # proctoring reminder mid-playout so pause/resume is observable.
        self.playout_gate: asyncio.Event | None = None

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, ev) -> None:
        for fn in self.handlers.get(event, []):
            fn(ev)

    def clear_user_turn(self) -> None:
        self.calls.append("clear_user_turn")

    async def interrupt(self, *, force: bool = False) -> None:
        self.calls.append(f"interrupt:{force}")

    def say(self, line: str, *, allow_interruptions: bool) -> _SpeechHandle:
        self.calls.append(f"say:{allow_interruptions}:{line}")
        return _SpeechHandle(self.calls, self.playout_gate)

    async def generate_reply(
        self, *, instructions: str, tool_choice: str
    ) -> None:
        self.calls.append(f"generate_reply:{tool_choice}:{instructions}")


class _FakeLocalParticipant:
    def __init__(self, room: "_FakeRoom", calls: list[str], ack_mute: bool) -> None:
        self._room = room
        self._calls = calls
        self._ack_mute = ack_mute

    async def publish_data(
        self,
        payload: str,
        *,
        reliable: bool,
        destination_identities: list[str] | None = None,
    ) -> None:
        msg = json.loads(payload)
        self._room.published.append(msg)
        if msg.get("type") == "ui:phase_changed":
            self._calls.append(f"phase:{msg['event']}:{msg.get('question_id')}")
            return
        if msg.get("type") == "ui:transcript":
            self._calls.append(
                f"ui:transcript:{msg['role']}:{msg['final']}:{msg['text']}"
            )
            return
        if msg.get("type") in ("ui:proctor_count", "ui:hr_questions", "ui:progress"):
            if destination_identities:
                msg["_to"] = list(destination_identities)  # targeted (HR-only) publish
            return  # asserted through room.published (order-free)
        self._calls.append(
            f"publish:{msg['action']}:{reliable}:"
            f"{','.join(destination_identities or [])}"
        )
        if msg["action"] == "mute" and self._ack_mute:
            self._room.emit(
                "data_received",
                _Packet(
                    {
                        "type": "control:mic_ack",
                        "action": "mute",
                        "lock_id": msg["lock_id"],
                        "ok": True,
                    }
                ),
            )


class _FakeRoom:
    def __init__(self, calls: list[str], *, ack_mute: bool = True) -> None:
        self.handlers: dict[str, list] = {}
        # Every publish_data payload, decoded (assert payload details directly).
        self.published: list[dict] = []
        self.local_participant = _FakeLocalParticipant(self, calls, ack_mute)
        # Participants already in the room at wiring time (the P14 sidecar
        # scan reads this, mirroring RoomIO's own init scan).
        self.remote_participants: dict = {}

    def on(self, event: str):
        def _decorator(fn):
            self.handlers.setdefault(event, []).append(fn)
            return fn

        return _decorator

    def emit(self, event: str, *args) -> None:
        for fn in self.handlers.get(event, []):
            fn(*args)


class _FakeContext:
    def __init__(self, room: _FakeRoom) -> None:
        self.room = room


class _FakeBackend:
    def __init__(self) -> None:
        self.appended: list[dict] = []

    async def end_interview(self, _interview_id: str) -> None:
        raise AssertionError("first proctoring reminder should not end interview")

    async def append_transcript_turn(
        self,
        interview_id: str,
        role: str,
        content: str,
        ts: float | None = None,
        *,
        phase_id: str | None = None,
        question_id: str | None = None,
        kind: str | None = None,
        by: str | None = None,
    ) -> bool:
        self.appended.append(
            {
                "interview_id": interview_id,
                "role": role,
                "content": content,
                "ts": ts,
                "phase_id": phase_id,
                "question_id": question_id,
                "kind": kind,
                "by": by,
            }
        )
        return True


class _FakeNow:
    """Controllable monotonic clock (the engine/PacingClock ``now`` idiom)."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _StubClock:
    """PacingClock stub: a fixed signal, activity is a no-op."""

    def __init__(self, signal: PacingSignal) -> None:
        self._signal = signal

    def signal(self) -> PacingSignal:
        return self._signal

    def note_activity(self) -> None:
        pass


class _CountingClock(_StubClock):
    """PacingClock stub that counts note_activity calls — the P14
    attribution check: candidate turns must count, hr sidecar turns must not."""

    def __init__(self, signal: PacingSignal) -> None:
        super().__init__(signal)
        self.activity = 0

    def note_activity(self) -> None:
        self.activity += 1


class _SpyDriver:
    """Driver spy: records engine-feeding calls. The hr sidecar must never
    reach it (P14); candidate turns reach note_candidate_turn only."""

    def __init__(self) -> None:
        self.candidate_turns: list[str] = []
        self.agent_turns: list[str] = []

    def note_candidate_turn(self, content: str) -> None:
        self.candidate_turns.append(content)
        return None

    def note_agent_turn(self, content: str) -> None:
        self.agent_turns.append(content)
        return None


class _FakeRecognizeStream:
    """Sidecar STT stream fake with the real StreamAdapter's timing: an
    interim hypothesis flows while frames arrive, finals are emitted ONLY by
    end_input() (the VAD tail commit after the pump drains the track), and a
    blank final is included so the consumer's skip branch is exercised.
    ``final_texts=None`` yields a closed stream (no events) so guard tests
    never leave a consumer blocked mid-iteration."""

    def __init__(self, final_texts: list[str] | None) -> None:
        self._final_texts = final_texts
        self._events: asyncio.Queue = asyncio.Queue()
        self.frames = 0
        self.ended = False
        if final_texts is None:
            self._events.put_nowait(None)

    def push_frame(self, _frame) -> None:
        self.frames += 1
        if self.frames == 1:
            # Growing hypothesis mid-utterance — interim, must be skipped.
            self._events.put_nowait(
                SimpleNamespace(
                    type=SpeechEventType.INTERIM_TRANSCRIPT,
                    alternatives=[SimpleNamespace(text="interim")],
                )
            )

    def end_input(self) -> None:
        self.ended = True
        # The tail commit: finals arrive only after the pump finished the
        # track — a final emitted here must still land (the P14 review
        # tail-commit claim). The blank one must be dropped.
        for text in self._final_texts or []:
            self._events.put_nowait(
                SimpleNamespace(
                    type=SpeechEventType.FINAL_TRANSCRIPT,
                    alternatives=[SimpleNamespace(text=text)],
                )
            )
        self._events.put_nowait(None)  # stream closed

    def __aiter__(self):
        return self

    async def __anext__(self):
        ev = await self._events.get()
        if ev is None:
            raise StopAsyncIteration
        return ev


class _FakeSidecarSTT:
    """Sidecar STT fake: every stream() call hands out one recognize stream —
    the wiring must open exactly one per accepted mic publication."""

    def __init__(self, final_texts: list[str] | None) -> None:
        self._final_texts = final_texts
        self.streams: list[_FakeRecognizeStream] = []

    def stream(self) -> _FakeRecognizeStream:
        stream = _FakeRecognizeStream(self._final_texts)
        self.streams.append(stream)
        return stream


class _FakeAudioStream:
    """rtc.AudioStream fake: from_track yields three frame events then ends —
    enough to prove the pump forwards every frame and commits the tail."""

    def __init__(self, frames: list) -> None:
        self._frames = frames

    @classmethod
    def from_track(cls, **_kwargs) -> "_FakeAudioStream":
        return cls([object(), object(), object()])

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._frames:
            return SimpleNamespace(frame=self._frames.pop(0))
        raise StopAsyncIteration


async def _wait_for_call(calls: list[str], prefix: str) -> None:
    async def _poll() -> None:
        while not any(call.startswith(prefix) for call in calls):
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_poll(), timeout=1.0)


def test_build_interviewer_agent_embeds_plan_in_instructions():
    plan = InterviewPlan(
        interview_brief="Candidate worked on Kafka internals. Ask: Explain ISR.",
        evaluation_brief="Score Kafka depth.",
        assignment_brief="Build a small streaming dashboard.",
    )
    cfg = SessionConfig(interview_id="iv")

    agent = build_interviewer_agent(plan, cfg, mcp_servers=[])

    assert "Kafka internals" in agent.instructions
    assert "Explain ISR." in agent.instructions
    assert "English" in agent.instructions

def test_vietnamese_turn_handling_uses_vad_and_configured_silence():
    cfg = SessionConfig(
        interview_id="iv",
        language="vi",
        silence_threshold_ms=1500,
        barge_in=True,
    )

    opts = _build_turn_handling(cfg)

    assert opts["turn_detection"] == "vad"
    assert opts["endpointing"]["min_delay"] == 1.5
    assert opts["interruption"]["enabled"] is True
    assert opts["preemptive_generation"]["enabled"] is False


async def test_proctoring_warning_mutes_mic_before_speaking():
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)
    closed = asyncio.Event()
    reminding = asyncio.Event()

    _wire_proctoring(
        session, ctx, closed, reminding, _FakeBackend(), "iv-1", "vi"
    )

    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected", "severity": "high"}),
    )
    await _wait_for_call(session.calls, "publish:restore")

    assert session.calls[0] == "publish:mute:True:candidate-iv-1"
    assert session.calls[1] == "clear_user_turn"
    assert session.calls[2] == "interrupt:True"
    assert session.calls[3].startswith("say:False:")
    assert session.calls[4] == "wait_for_playout"
    assert session.calls[5] == "clear_user_turn"
    assert session.calls[6] == "publish:restore:True:candidate-iv-1"


async def test_proctoring_warning_publishes_the_count_to_the_room():
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, asyncio.Event(), asyncio.Event(), _FakeBackend(), "iv-1", "vi"
    )
    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "tab_switch", "severity": "high"}),
    )
    await _wait_for_call(session.calls, "publish:restore")

    counts = [m for m in room.published if m["type"] == "ui:proctor_count"]
    assert counts == [{
        "type": "ui:proctor_count", "count": 1, "max": 5,
        "kind": "tab_switch", "ending": False,
    }]

    # A reloaded page / late observer gets the current count again.
    room.emit("participant_connected", object())
    await asyncio.sleep(0)
    counts = [m for m in room.published if m["type"] == "ui:proctor_count"]
    assert len(counts) == 2 and counts[-1]["count"] == 1


async def test_low_severity_and_unknown_kinds_are_not_counted():
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, asyncio.Event(), asyncio.Event(), _FakeBackend(), "iv-1", "en"
    )
    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "gaze_away", "severity": "low"}),
    )
    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "made_up", "severity": "high"}),
    )
    room.emit("participant_connected", object())
    await asyncio.sleep(0.01)

    assert [m for m in room.published if m["type"] == "ui:proctor_count"] == []


async def test_proctoring_warning_continues_when_mic_ack_times_out(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)
    session = _FakeSession()
    room = _FakeRoom(session.calls, ack_mute=False)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, asyncio.Event(), asyncio.Event(), _FakeBackend(), "iv-1", "vi"
    )

    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected", "severity": "high"}),
    )
    await _wait_for_call(session.calls, "publish:restore")

    assert any(call.startswith("say:False:") for call in session.calls)
    assert session.calls[-1] == "publish:restore:True:candidate-iv-1"


# --------------------------------------------------------------------------
# Question engine (P10b)
# --------------------------------------------------------------------------

QUIZ_1 = "What is data leakage in one sentence?"
QUIZ_2 = "Precision versus recall — when would you optimise recall?"
QA_1 = "How do you frame a churn problem?"

# Deterministic engine interjection lines (the real ones are random.choice'd
# from sample-reprompt.json; tests pin single lines via monkeypatch).
_DETERMINISTIC_LINES = {
    "reprompt": {"en": ["REPROMPT-LINE"]},
    "skip": {"en": ["SKIP-LINE"]},
}


def _paced_phases():
    return [
        PlanPhase(
            id="ph-intro", kind="intro", title="Opening",
            questions=[PlanQuestion(id="intro-1", text="Tell me about yourself.")],
        ),
        PlanPhase(
            id="ph-quiz", kind="quiz", title="Knowledge checks",
            questions=[
                PlanQuestion(id="quiz-1", text=QUIZ_1),
                PlanQuestion(id="quiz-2", text=QUIZ_2),
            ],
        ),
        PlanPhase(
            id="ph-qa", kind="qa", title="Core competency",
            questions=[PlanQuestion(id="qa-1", text=QA_1)],
        ),
    ]


def _paced_plan() -> InterviewPlan:
    return InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a",
        phases=_paced_phases(),
    )


def _engine_config(**over) -> SessionConfig:
    base = dict(
        interview_id="iv",
        question_engine_enabled=True,
        per_question_silence_sec=2,
    )
    base.update(over)
    return SessionConfig(**base)


def _make_driver(**cfg_over):
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    driver = _build_driver(
        session, _paced_plan(), _engine_config(**cfg_over), closed, reminding,
        now=now,
    )
    assert driver is not None
    return session, driver, closed, reminding, now


def test_build_driver_gates_on_flag_and_paced_questions():
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    plan_v1 = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a"
    )
    plan_unpaced = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a",
        phases=[
            PlanPhase(id="ph-intro", kind="intro", title="Opening",
                      questions=[PlanQuestion(id="i", text="hi")]),
            PlanPhase(id="ph-wrap", kind="wrapup", title="Closing",
                      questions=[PlanQuestion(id="w", text="bye")]),
        ],
    )

    # Flag off → legacy flow even with a v2 plan.
    assert _build_driver(
        session, _paced_plan(),
        SessionConfig(interview_id="iv", question_engine_enabled=False),
        closed, reminding,
    ) is None
    # Flag on but v1 plan (no phases[]) → legacy flow.
    assert _build_driver(
        session, plan_v1, _engine_config(), closed, reminding
    ) is None
    # Flag on but only non-paced kinds (intro/wrapup) → nothing to pace.
    assert _build_driver(
        session, plan_unpaced, _engine_config(), closed, reminding
    ) is None
    # Flag on + paced questions → driver over the paced set.
    driver = _build_driver(
        session, _paced_plan(), _engine_config(), closed, reminding
    )
    assert driver is not None
    assert driver.owns_wait() is True


def test_engine_prompt_variant_gates_on_flag_and_plan():
    plan_v1 = InterviewPlan(
        interview_brief="b", evaluation_brief="e", assignment_brief="a"
    )

    assert "QUESTION ENGINE ACTIVE" in build_system_prompt(
        _paced_plan(), _engine_config()
    )
    assert "QUESTION ENGINE ACTIVE" not in build_system_prompt(
        _paced_plan(), SessionConfig(interview_id="iv", question_engine_enabled=False)
    )
    # v1 plan keeps the legacy prompt even with the flag on.
    assert "QUESTION ENGINE ACTIVE" not in build_system_prompt(
        plan_v1, _engine_config()
    )
    # Vietnamese sessions get the Vietnamese directive.
    assert "QUESTION ENGINE ĐANG BẬT" in build_system_prompt(
        _paced_plan(), _engine_config(language="vi")
    )


async def test_driver_asks_first_question_verbatim_and_broadcasts():
    session, driver, _closed, _reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    await _wait_for_call(session.calls, "phase:ask:quiz-1")

    assert f"say:True:{QUIZ_1}" in session.calls
    assert driver.owns_wait() is True


async def test_candidate_answer_advances_after_llm_reaction():
    session, driver, _closed, _reminding, _now = _make_driver()
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # A real answer advances the engine internally — but the next question
    # waits for the LLM's reaction (no new say yet).
    tags = driver.note_candidate_turn(
        "Leakage means target data sneaking into the features."
    )
    # P12: _TurnTags carries a 4th field (by — who issued a skip); it is None
    # on answer/followup turns (only skip lines carry an attribution).
    assert tuple(tags) == ("ph-quiz", "quiz-1", "answer", None)
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    # The LLM reaction lands (an agent turn) → tagged followup, and only then
    # the next planned question is asked verbatim.
    rtags = driver.note_agent_turn("Nice, that is the right idea.")
    assert tuple(rtags) == ("ph-quiz", "quiz-1", "followup", None)
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")


async def test_silence_reprompts_once_then_skips(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # Silence past the threshold → the one re-prompt (spoken verbatim).
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")
    assert session.calls.count("say:True:REPROMPT-LINE") == 1

    # Silence continues → skip line + the next question.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    # Broadcasts: reprompted, skipped, then the next ask.
    assert "phase:reprompted:quiz-1" in session.calls
    assert "phase:skipped:quiz-1" in session.calls
    assert "phase:ask:quiz-2" in session.calls


async def test_babble_never_advances_or_resets_the_clock(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # Filler-only turns are babble: untagged, engine untouched.
    assert driver.note_candidate_turn("uh") is None
    assert driver.note_candidate_turn("um hm") is None

    # The babble never reset the silence clock → the re-prompt still fires.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_stale_pending_fires_without_reaction():
    # No LLM reaction ever lands (generation failed) → the loop's stale
    # recovery asks the next question anyway; the engine never stalls.
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    engine = QuestionEngine(_paced_phases(), per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(
        session, engine, closed, reminding, reaction_timeout=1.0, now=now
    )
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    driver.note_candidate_turn("A real answer to the first question.")
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    now.advance(1.5)  # past the reaction timeout
    driver.tick()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")


async def test_exhaustion_from_answer_wraps_up_via_llm():
    # Single paced question: the answer exhausts the engine; after the LLM
    # reaction, the wrap-up is handed to the LLM with the engine instruction.
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    phases = [
        PlanPhase(id="ph-quiz", kind="quiz", title="Knowledge",
                  questions=[PlanQuestion(id="quiz-1", text=QUIZ_1)]),
    ]
    engine = QuestionEngine(phases, per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(session, engine, closed, reminding, now=now)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    assert driver.note_candidate_turn("A real answer to the only question.")
    driver.note_agent_turn("Thanks, that covers it.")
    await _wait_for_call(session.calls, "generate_reply:none:")

    assert session.calls[-1] == (
        f"generate_reply:none:{WRAP_UP_INSTRUCTIONS['en']}"
    )
    assert driver.owns_wait() is False


async def test_silence_at_last_question_exhausts_with_skip_line(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session = _FakeSession()
    closed = asyncio.Event()
    reminding = asyncio.Event()
    now = _FakeNow()
    phases = [
        PlanPhase(id="ph-quiz", kind="quiz", title="Knowledge",
                  questions=[PlanQuestion(id="quiz-1", text=QUIZ_1)]),
    ]
    engine = QuestionEngine(phases, per_question_silence_sec=2, now=now)
    driver = QuestionEngineDriver(session, engine, closed, reminding, now=now)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")

    # Silence continues at the LAST question → skip line + exhaustion, no
    # further question, then the wrap-up instruction.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, "generate_reply:none:")

    assert session.calls[-1] == (
        f"generate_reply:none:{WRAP_UP_INSTRUCTIONS['en']}"
    )
    assert driver.owns_wait() is False


async def test_proctoring_reminder_pauses_engine(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    monkeypatch.setattr(agent_module, "_PROCTOR_REMINDER_COOLDOWN", 0.0)
    session, driver, closed, reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    ctx = _FakeContext(room)

    _wire_proctoring(
        session, ctx, closed, reminding, _FakeBackend(), "iv-1", "vi", driver
    )
    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    # A high violation mid-wait: the reminder speaks; hold its playout open.
    gate = asyncio.Event()
    session.playout_gate = gate
    room.emit(
        "data_received",
        _Packet({"type": "proctor:violation", "kind": "phone_detected",
                 "severity": "high"}),
    )
    await _wait_for_call(session.calls, "say:False:")

    # While the reminder plays the engine is frozen: fake time keeps running
    # but neither the engine nor tick() may speak.
    now.advance(30.0)
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 2

    # Reminder finishes → engine resumes, but the frozen 30s never counted.
    gate.set()
    await _wait_for_call(session.calls, "publish:restore")
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 2

    # Active silence past the threshold → the re-prompt fires normally.
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_switch_mode_pauses_and_resumes_engine(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    assert driver.owns_wait() is True

    # Coding phase: the engine freezes (its questions belong to interview
    # mode); DEAD_AIR ownership is released back to the session.
    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "code"}),
    )
    assert driver.owns_wait() is False
    now.advance(30.0)
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 1

    # Back to interview mode: frozen time never counted, cadence resumes.
    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "interview"}),
    )
    assert driver.owns_wait() is True
    driver.tick()
    assert len([c for c in session.calls if c.startswith("say:")]) == 1
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_engine_turns_tagged_through_transcript_wiring(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, _now = _make_driver()
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)
    _wire_transcript(session, backend, "iv-1", transcript, clock, driver)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    # The ask's own conversation item lands (post-playout in real life).
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_1))

    # The candidate answers; the LLM reacts; the next question is asked.
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data in the features."),
    )
    session.emit("conversation_item_added", _ItemEvent("assistant", "Good."))
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_2))
    await asyncio.sleep(0.05)  # drain the incremental flush tasks

    assert [(t.role, t.kind, t.question_id) for t in transcript.turns()] == [
        ("agent", "ask", "quiz-1"),
        ("candidate", "answer", "quiz-1"),
        ("agent", "followup", "quiz-1"),
        ("agent", "ask", "quiz-2"),
    ]
    # The flushed wire bodies carry the tags additively.
    assert [b["kind"] for b in backend.appended] == [
        "ask", "answer", "followup", "ask",
    ]
    assert [b["question_id"] for b in backend.appended] == [
        "quiz-1", "quiz-1", "quiz-1", "quiz-2",
    ]


async def test_finalized_turns_publish_ui_transcript(monkeypatch):
    """P11: every finalized turn reaches the room as ui:transcript, final and
    tagged when the engine drives the turn (works with the flag off too)."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)
    _wire_transcript(session, backend, "iv-1", transcript, clock, driver, room)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_1))
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data in the features."),
    )
    await asyncio.sleep(0.05)  # drain the publish + flush tasks

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert len(transcripts) == 2
    assert transcripts[0]["role"] == "agent"
    assert transcripts[0]["text"] == QUIZ_1
    assert transcripts[0]["final"] is True
    assert transcripts[0]["question_id"] == "quiz-1"
    assert transcripts[0]["phase_id"] == "ph-quiz"
    assert transcripts[1]["role"] == "candidate"
    assert transcripts[1]["final"] is True
    assert transcripts[1]["question_id"] == "quiz-1"
    # The publish and the backend flush carry the same ts (dedupe key).
    assert transcripts[1]["ts"] == backend.appended[1]["ts"]


async def test_flag_off_turns_still_publish_ui_transcript():
    """ui:transcript is not gated on the engine flag: legacy sessions stream
    the transcript too (untagged)."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    _wire_transcript(
        session, backend, "iv-1", TranscriptLog(), _StubClock(PacingSignal.ON_TRACK),
        None, room,
    )

    session.emit("conversation_item_added", _ItemEvent("assistant", "Welcome."))
    session.emit("conversation_item_added", _ItemEvent("user", "Hi, ready."))
    await asyncio.sleep(0.05)

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert [(m["role"], m["text"], m["final"]) for m in transcripts] == [
        ("agent", "Welcome.", True),
        ("candidate", "Hi, ready.", True),
    ]
    assert all("question_id" not in m and "phase_id" not in m for m in transcripts)


class _FakeModuleTime:
    """Pins the agent module's ``time.monotonic`` (the throttle window) while
    every other attribute — ``time.time()`` for the ts field — delegates to
    the real module. Starts above the window so the first interim clears the
    ``0.0`` sentinel."""

    def __init__(self) -> None:
        self.monotonic_now = 100.0

    def monotonic(self) -> float:
        return self.monotonic_now

    def __getattr__(self, name: str):  # noqa: ANN202
        return getattr(time, name)


async def test_interim_transcribed_publishes_throttled(monkeypatch):
    """P11: interim STT hypotheses stream to the room as final:false, at most
    one per ``_UI_INTERIM_MIN_INTERVAL`` — and the throttle RELEASES once the
    window elapses. Finals never take this path."""
    import app.agents.interview.agent as agent_module

    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    _wire_transcript(
        session, backend, "iv-1", TranscriptLog(),
        _StubClock(PacingSignal.ON_TRACK), None, room,
    )

    fake_time = _FakeModuleTime()
    monkeypatch.setattr(agent_module, "time", fake_time)

    def _interim(text: str, *, final: bool = False) -> None:
        session.emit(
            "user_input_transcribed",
            SimpleNamespace(transcript=text, is_final=final),
        )

    _interim("Leakage means")  # t=100.0 → first publish clears the sentinel
    fake_time.monotonic_now = 100.2
    _interim("Leakage means target data")  # 0.2s later → throttled away
    fake_time.monotonic_now = 100.7
    # 0.7s since the last publish → the window elapsed, the throttle releases
    _interim("Leakage means target data in features.")
    _interim("Final text.", final=True)
    await asyncio.sleep(0.05)

    transcripts = [m for m in room.published if m["type"] == "ui:transcript"]
    assert [(m["role"], m["text"], m["final"]) for m in transcripts] == [
        ("candidate", "Leakage means", False),
        ("candidate", "Leakage means target data in features.", False),
    ]
    # The final never arrives via this path (conversation_item_added owns it)
    # and nothing was persisted for the interim.
    assert not any(m["final"] for m in transcripts)
    assert backend.appended == []


async def test_flag_off_transcript_stays_untagged():
    # driver=None (flag off): turns flow exactly as before — no engine says,
    # no broadcasts, no tags on turns or flush bodies.
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _StubClock(PacingSignal.ON_TRACK)

    _wire_transcript(session, backend, "iv-1", transcript, clock)
    assert _build_driver(
        session, _paced_plan(),
        SessionConfig(interview_id="iv", question_engine_enabled=False),
        asyncio.Event(), asyncio.Event(),
    ) is None

    session.emit("conversation_item_added", _ItemEvent("assistant", "Welcome."))
    session.emit("conversation_item_added", _ItemEvent("user", "Hi, ready."))
    await asyncio.sleep(0.05)

    assert [(t.role, t.content) for t in transcript.turns()] == [
        ("agent", "Welcome."), ("candidate", "Hi, ready."),
    ]
    assert all(
        t.phase_id is None and t.question_id is None and t.kind is None
        for t in transcript.turns()
    )
    assert [b["kind"] for b in backend.appended] == [None, None]
    assert not any(c.startswith("phase:") for c in session.calls)


async def test_run_pacing_suppresses_dead_air_while_engine_owns_wait():
    session = _FakeSession()
    clock = _StubClock(PacingSignal.DEAD_AIR)
    closed = asyncio.Event()
    driver = SimpleNamespace(tick=lambda: None, owns_wait=lambda: True)

    task = asyncio.create_task(
        _run_pacing(session, clock, closed, asyncio.Event(), driver)
    )
    await asyncio.sleep(2.3)  # at least two 1s ticks
    closed.set()
    await asyncio.wait_for(task, timeout=1.0)

    assert not any(c.startswith("generate_reply:") for c in session.calls)


async def test_run_pacing_dead_air_nudges_once_engine_released():
    session = _FakeSession()
    clock = _StubClock(PacingSignal.DEAD_AIR)
    closed = asyncio.Event()
    driver = SimpleNamespace(tick=lambda: None, owns_wait=lambda: False)

    task = asyncio.create_task(
        _run_pacing(session, clock, closed, asyncio.Event(), driver)
    )
    await asyncio.sleep(1.35)  # one 1s tick
    closed.set()
    await asyncio.wait_for(task, timeout=1.0)

    assert any(
        c.startswith("generate_reply:none:The candidate has gone quiet")
        for c in session.calls
    )


# --------------------------------------------------------------------------
# HR observer controls (P12)
# --------------------------------------------------------------------------


async def _wait_engine_idle(driver: QuestionEngineDriver) -> None:
    """Wait for the driver's single-flight speech task to finish.

    hr_skip() parks while ``_task`` is still playing, so the tests must know
    the task settled before asserting an immediate skip (or a park). Reads
    the private task on purpose — the alternative (fixed sleeps) is racy.
    """

    async def _poll() -> None:
        while driver._task is not None and not driver._task.done():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(_poll(), timeout=1.0)


async def test_hr_skip_sender_trust_and_immediate_attribution(monkeypatch):
    """hr:skip_question honored from the backend relay and an hr- identity,
    dropped from anyone else — and an immediate skip is attributed to hr."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv")

    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    await _wait_engine_idle(driver)

    # Server relay (participant=None): the backend's POST /hr/control path.
    room.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    await _wait_engine_idle(driver)

    # An hr- identity (defense in depth — the observer token is subscribe-only
    # and cannot publish data at all, so this only fires on a compromised one).
    room.emit(
        "data_received",
        _Packet({"type": "hr:skip_question"}, identity="hr-iv"),
    )
    await _wait_for_call(session.calls, f"say:True:{QA_1}")
    await _wait_engine_idle(driver)

    # A candidate identity is a spoof — dropped, nothing spoken or broadcast.
    room.emit(
        "data_received",
        _Packet({"type": "hr:skip_question"}, identity="candidate-iv"),
    )
    await asyncio.sleep(0.05)
    assert session.calls.count("say:True:SKIP-LINE") == 2
    assert "phase:skipped:qa-1" not in session.calls

    skipped = [
        m
        for m in room.published
        if m.get("type") == "ui:phase_changed" and m.get("event") == "skipped"
    ]
    assert [m.get("question_id") for m in skipped] == ["quiz-1", "quiz-2"]
    assert [m.get("by") for m in skipped] == ["hr", "hr"]


async def test_hr_skip_parks_while_reply_plays_then_fires_at_boundary(
    monkeypatch,
):
    """An HR skip never cuts a playing reply: it parks and fires when the LLM
    reaction lands — threaded through as by=hr on the skip line + broadcast."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    _wire_transcript(
        session, backend, "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), driver, room,
    )
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv-1")

    gate = asyncio.Event()
    session.playout_gate = gate  # the ask's playout holds the task open
    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    assert driver._task is not None
    assert not driver._task.done()

    # Skip while the ask plays → parked, nothing spoken yet.
    room.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await asyncio.sleep(0.05)
    assert not any("SKIP-LINE" in c for c in session.calls)
    assert driver._pending_by == "hr"

    # The ask lands; its own conversation item must NOT fire the parked skip.
    gate.set()
    await _wait_engine_idle(driver)
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_1))
    await asyncio.sleep(0.05)
    assert not any("SKIP-LINE" in c for c in session.calls)

    # The candidate answers while parked: untagged — the HR skip owns the
    # pending slot, so the answer cannot advance the engine.
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data in the features."),
    )
    await asyncio.sleep(0.05)
    assert all(t.kind != "answer" for t in transcript.turns())

    # The LLM reaction lands → the safe boundary → the skip fires as hr.
    session.emit("conversation_item_added", _ItemEvent("assistant", "Good."))
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    session.emit("conversation_item_added", _ItemEvent("assistant", "SKIP-LINE"))
    session.emit("conversation_item_added", _ItemEvent("assistant", QUIZ_2))
    await asyncio.sleep(0.05)  # drain the flush tasks

    assert driver._pending is None
    assert driver._pending_by is None
    # The skip line's turn is tagged kind=skip by=hr, and so is its flush body.
    assert [(t.role, t.kind, t.by) for t in transcript.turns()] == [
        ("agent", "ask", None),
        ("candidate", None, None),
        ("agent", "followup", None),
        ("agent", "skip", "hr"),
        ("agent", "ask", None),
    ]
    assert [b["by"] for b in backend.appended] == [None, None, None, "hr", None]
    skipped = [
        m
        for m in room.published
        if m.get("type") == "ui:phase_changed" and m.get("event") == "skipped"
    ]
    assert [m.get("by") for m in skipped] == ["hr"]


async def test_hr_skip_ignored_without_engine_or_in_code_mode(monkeypatch):
    import app.agents.interview.agent as agent_module

    # No driver (flag off): the relay is dropped with a log, never a crash.
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    _wire_hr_control(
        session, _FakeContext(room), asyncio.Event(), asyncio.Event(), None, "iv-1"
    )
    room.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await asyncio.sleep(0.05)
    assert not any(c.startswith("say:") for c in session.calls)

    # Code mode: the engine is frozen for the coding assignment — ignored.
    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session2, driver2, closed2, reminding2, _now2 = _make_driver()
    room2 = _FakeRoom(session2.calls)
    driver2.wire_room(room2)
    _wire_hr_control(
        session2, _FakeContext(room2), closed2, reminding2, driver2, "iv-1"
    )
    driver2.start()
    await _wait_for_call(session2.calls, "say:True:")
    await _wait_engine_idle(driver2)
    room2.emit("data_received", _Packet({"type": "ui:switch_mode", "mode": "code"}))
    room2.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await asyncio.sleep(0.05)
    assert not any("SKIP-LINE" in c for c in session2.calls)


async def test_silence_skip_attributed_to_engine(monkeypatch):
    """The silence auto-skip shares the skip line + broadcast, attributed to
    the engine (by=engine) — the one other value the UI accepts."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, _closed, _reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    _wire_transcript(
        session, backend, "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), driver, room,
    )

    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    await _wait_engine_idle(driver)

    now.advance(2.0)  # silence → the one re-prompt
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")
    await _wait_engine_idle(driver)
    session.emit("conversation_item_added", _ItemEvent("assistant", "REPROMPT-LINE"))

    now.advance(2.0)  # silence continues → skip (attributed to the engine)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_engine_idle(driver)
    session.emit("conversation_item_added", _ItemEvent("assistant", "SKIP-LINE"))
    await asyncio.sleep(0.05)  # drain the flush tasks

    skipped = [
        m
        for m in room.published
        if m.get("type") == "ui:phase_changed" and m.get("event") == "skipped"
    ]
    assert [m.get("by") for m in skipped] == ["engine"]
    assert [(t.kind, t.by) for t in transcript.turns() if t.kind == "skip"] == [
        ("skip", "engine")
    ]
    assert [b["by"] for b in backend.appended if b["kind"] == "skip"] == ["engine"]


async def test_hr_mic_relay_targeted_and_sender_checked():
    """hr:mic re-publishes a targeted control:mic (the stock client only
    honors the worker's targeted publishes) — and only from trusted senders."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    _wire_hr_control(
        session, _FakeContext(room), asyncio.Event(), asyncio.Event(), None, "iv-1"
    )

    room.emit("data_received", _Packet({"type": "hr:mic", "action": "mute"}))
    await _wait_for_call(session.calls, "publish:mute:True:candidate-iv-1")
    room.emit("data_received", _Packet({"type": "hr:mic", "action": "unmute"}))
    await _wait_for_call(session.calls, "publish:restore:True:candidate-iv-1")

    mic = [m for m in room.published if m.get("type") == "control:mic"]
    assert [(m["action"], m["reason"]) for m in mic] == [
        ("mute", "hr_control"),
        ("restore", "hr_control"),
    ]
    assert all(m["lock_id"].startswith("hr-") for m in mic)

    # A candidate-published hr:mic is a spoof — dropped, nothing relayed.
    room.emit(
        "data_received",
        _Packet(
            {"type": "hr:mic", "action": "mute"}, identity="candidate-iv-1"
        ),
    )
    await asyncio.sleep(0.05)
    assert len([m for m in room.published if m.get("type") == "control:mic"]) == 2


async def test_hr_say_guards_and_single_flight():
    """hr:say (tier 1.5): empty text, a playing proctoring reminder, a busy
    speak-as line, or an untrusted sender — all dropped before any speech."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    reminding = asyncio.Event()
    _wire_hr_control(
        session, _FakeContext(room), asyncio.Event(), reminding, None, "iv-1"
    )

    # Empty text: dropped.
    room.emit("data_received", _Packet({"type": "hr:say", "message": "   "}))
    # A proctoring reminder is playing: dropped.
    reminding.set()
    room.emit("data_received", _Packet({"type": "hr:say", "message": "Hold on."}))
    reminding.clear()
    # Untrusted sender: dropped.
    room.emit(
        "data_received",
        _Packet({"type": "hr:say", "message": "Spoofed."}, identity="candidate-iv-1"),
    )
    await asyncio.sleep(0.05)
    assert not any(c.startswith("say:") for c in session.calls)

    # First line speaks; a second while it plays is dropped (single flight).
    gate = asyncio.Event()
    session.playout_gate = gate
    room.emit("data_received", _Packet({"type": "hr:say", "message": "First line."}))
    await _wait_for_call(session.calls, "say:True:First line.")
    room.emit("data_received", _Packet({"type": "hr:say", "message": "Second line."}))
    await asyncio.sleep(0.05)
    assert session.calls.count("say:True:First line.") == 1
    assert not any("Second line." in c for c in session.calls)

    # The line finishes; an hr- identity may then speak the next one.
    gate.set()
    await asyncio.sleep(0.05)
    room.emit(
        "data_received",
        _Packet({"type": "hr:say", "message": "Next line."}, identity="hr-iv-1"),
    )
    await _wait_for_call(session.calls, "say:True:Next line.")


async def test_untrusted_control_mic_reasserted_during_reminder():
    """A candidate-published control:mic is dropped, and while a proctoring
    reminder holds the mic lock the worker re-asserts the mute within RTT."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    closed = asyncio.Event()
    reminding = asyncio.Event()
    gate = asyncio.Event()
    session.playout_gate = gate  # hold the reminder mid-speech

    _wire_proctoring(
        session, _FakeContext(room), closed, reminding, _FakeBackend(), "iv-1", "vi"
    )

    room.emit(
        "data_received",
        _Packet(
            {"type": "proctor:violation", "kind": "phone_detected", "severity": "high"}
        ),
    )
    await _wait_for_call(session.calls, "say:False:")
    assert reminding.is_set()

    # Spoofed restore from the candidate's own browser session: dropped, and
    # the mute re-asserted (a fresh lock, same proctoring reason).
    room.emit(
        "data_received",
        _Packet(
            {"type": "control:mic", "action": "restore", "lock_id": "spoof-1"},
            identity="candidate-iv-1",
        ),
    )
    await asyncio.sleep(0.05)
    mutes = [
        m for m in room.published
        if m.get("type") == "control:mic" and m["action"] == "mute"
    ]
    assert len(mutes) == 2
    assert mutes[1]["lock_id"].startswith("reassert-")
    assert mutes[1]["reason"] == "proctoring_warning"
    # The spoofed restore itself never reached the wire.
    assert not any(
        m.get("type") == "control:mic" and m["action"] == "restore"
        for m in room.published
    )

    # Trusted senders (the worker itself / an HR relay / the backend): nothing
    # to apply, nothing re-asserted.
    for sender in ("agent-iv-1", "hr-iv-1", None):
        room.emit(
            "data_received",
            _Packet(
                {"type": "control:mic", "action": "restore", "lock_id": "x"},
                identity=sender,
            ),
        )
    await asyncio.sleep(0.05)
    assert len([m for m in room.published if m.get("type") == "control:mic"]) == 2

    # The reminder itself still restores once it finishes.
    gate.set()
    await _wait_for_call(session.calls, "publish:restore:True:candidate-iv-1")


async def test_proctor_violation_from_participant_sender_dropped():
    """proctor:violation only ever arrives via the backend relay — a
    participant publishing one is spoofing agent warnings: dropped."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    _wire_proctoring(
        session, _FakeContext(room), asyncio.Event(), asyncio.Event(),
        _FakeBackend(), "iv-1", "vi",
    )

    room.emit(
        "data_received",
        _Packet(
            {"type": "proctor:violation", "kind": "phone_detected", "severity": "high"},
            identity="candidate-iv-1",
        ),
    )
    room.emit(
        "data_received",
        _Packet(
            {"type": "proctor:violation", "kind": "phone_detected", "severity": "high"},
            identity="hr-iv-1",
        ),
    )
    await asyncio.sleep(0.05)

    assert session.calls == []
    assert room.published == []


async def test_switch_mode_participant_sender_dropped():
    """ui:switch_mode is backend-relayed only — a participant publishing one
    (even an hr identity) must not freeze or resume the engine."""
    session, driver, _closed, _reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)

    driver.start()
    await _wait_for_call(session.calls, "say:True:")

    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "code"}, identity="candidate-iv-1"),
    )
    room.emit(
        "data_received",
        _Packet({"type": "ui:switch_mode", "mode": "code"}, identity="hr-iv-1"),
    )
    assert driver.owns_wait() is True

    # Only the backend's own relay flips the mode.
    room.emit("data_received", _Packet({"type": "ui:switch_mode", "mode": "code"}))
    assert driver.owns_wait() is False


async def test_hr_say_lands_as_followup_in_transcript(monkeypatch):
    """The tier-1.5 spoken line flows through the normal pipeline: a
    finalized agent turn, tagged followup inside the current question."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    _wire_transcript(
        session, backend, "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), driver, room,
    )
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv-1")

    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    await _wait_engine_idle(driver)

    spoken = "Please mention a concrete failure mode."
    room.emit("data_received", _Packet({"type": "hr:say", "message": spoken}))
    await _wait_for_call(session.calls, f"say:True:{spoken}")
    session.emit("conversation_item_added", _ItemEvent("assistant", spoken))
    await asyncio.sleep(0.05)  # drain the publish + flush tasks

    assert [(t.role, t.kind, t.question_id, t.by) for t in transcript.turns()] == [
        ("agent", "followup", "quiz-1", None)
    ]
    assert [b["kind"] for b in backend.appended] == ["followup"]
    published = [
        m for m in room.published
        if m.get("type") == "ui:transcript" and m["text"] == spoken
    ]
    assert len(published) == 1
    assert published[0]["final"] is True


async def test_hr_skip_in_answer_window_replaces_parked_ask_and_drops_double_press(
    monkeypatch,
):
    """An HR skip in the answer→reaction window (the next ask is parked
    pending the LLM reaction) replaces the parked ask — its question is the
    one force_skip skips — and the skip line is attributed to that question,
    not the one just answered (P12 review). A second press while the skip is
    parked is dropped: one skip must not silently swallow two questions."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    _wire_transcript(
        session, backend, "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), driver, room,
    )
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv-1")

    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    await _wait_engine_idle(driver)

    # The candidate answers quiz-1 → the quiz-2 ask parks pending the LLM
    # reaction (the answer→reaction window).
    session.emit(
        "conversation_item_added",
        _ItemEvent("user", "Leakage means target data sneaking into the features."),
    )
    await asyncio.sleep(0.05)
    assert driver._pending is not None
    assert driver._pending_by is None

    # Skip mid-window: quiz-2 — the parked ask's question — is the one
    # skipped, and the parked ask is REPLACED by the skip action (never
    # re-asked after the boundary fires).
    room.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await asyncio.sleep(0.05)
    assert driver._pending_by == "hr"
    assert not any(QUIZ_2 in c for c in session.calls)
    assert not any("SKIP-LINE" in c for c in session.calls)

    # A second press while one is parked: dropped. Undropped it would
    # force-skip qa-1 too (the last paced question) and exhaust the set.
    room.emit("data_received", _Packet({"type": "hr:skip_question"}))
    await asyncio.sleep(0.05)

    # An hr:say in the same window is dropped too — an action is parked
    # (hr_say_busy), so the line would stack on the in-flight exchange.
    room.emit("data_received", _Packet({"type": "hr:say", "message": "Hold on."}))
    await asyncio.sleep(0.05)
    assert not any("Hold on." in c for c in session.calls)

    # The reaction lands → the safe boundary → the skip fires as hr, and only
    # then the question AFTER the skipped one is asked.
    session.emit("conversation_item_added", _ItemEvent("assistant", "Good."))
    await _wait_for_call(session.calls, "say:True:SKIP-LINE")
    await _wait_for_call(session.calls, f"say:True:{QA_1}")
    session.emit("conversation_item_added", _ItemEvent("assistant", "SKIP-LINE"))
    session.emit("conversation_item_added", _ItemEvent("assistant", QA_1))
    await asyncio.sleep(0.05)  # drain the flush tasks

    assert session.calls.count("say:True:SKIP-LINE") == 1
    assert not any(QUIZ_2 in c for c in session.calls)  # never asked, ever
    assert driver._pending is None
    assert driver._pending_by is None
    # The skip is attributed to the SKIPPED question (quiz-2), not the one
    # the candidate just answered (quiz-1) — the old misattribution.
    assert [
        (t.kind, t.question_id, t.by)
        for t in transcript.turns()
        if t.kind == "skip"
    ] == [("skip", "quiz-2", "hr")]
    assert [
        b["question_id"] for b in backend.appended if b["kind"] == "skip"
    ] == ["quiz-2"]
    skipped = [
        m
        for m in room.published
        if m.get("type") == "ui:phase_changed" and m.get("event") == "skipped"
    ]
    assert [(m.get("question_id"), m.get("by")) for m in skipped] == [
        ("quiz-2", "hr")
    ]
    # The double press never exhausted the paced set either.
    assert not any(
        m.get("event") == "exhausted"
        for m in room.published
        if m.get("type") == "ui:phase_changed"
    )


async def test_hr_say_engine_busy_drop_and_pacing_frozen_while_line_plays(
    monkeypatch,
):
    """hr:say is dropped while the engine has speech in flight (it would stack
    a second live handle on the in-flight ask), and while the line does play
    the engine's pacing loop is frozen — no reprompt/skip may fire underneath
    it. The silence that elapses DURING the line is frozen with the engine
    (an HR line must not burn the candidate's thinking budget); fresh silence
    after it re-prompts as usual (P12 review)."""
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room)
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv-1")

    # Engine speech in flight (the quiz-1 ask is still playing) → dropped.
    gate = asyncio.Event()
    session.playout_gate = gate
    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    room.emit("data_received", _Packet({"type": "hr:say", "message": "Hold on."}))
    await asyncio.sleep(0.05)
    assert not any("Hold on." in c for c in session.calls)

    # The ask lands → the engine is idle → the line speaks, and while it
    # plays the pacing loop is frozen (say_pause).
    gate.set()
    await _wait_engine_idle(driver)
    gate2 = asyncio.Event()
    session.playout_gate = gate2
    spoken = "Please restate your answer."
    room.emit("data_received", _Packet({"type": "hr:say", "message": spoken}))
    await _wait_for_call(session.calls, f"say:True:{spoken}")
    assert driver._say_pauses == 1

    # Silence past the threshold + the 1s probe → frozen: nothing fires
    # underneath the HR line.
    now.advance(2.0)
    driver.tick()
    await asyncio.sleep(0.05)
    assert not any("REPROMPT-LINE" in c for c in session.calls)
    assert not any("SKIP-LINE" in c for c in session.calls)

    # The line ends → the loop thaws, but the 2s that elapsed during it were
    # paused with the engine (not counted against the candidate) — a fresh
    # 2s of silence now fires the re-prompt.
    gate2.set()
    await asyncio.sleep(0.05)
    assert driver._say_pauses == 0
    now.advance(2.0)
    driver.tick()
    await _wait_for_call(session.calls, "say:True:REPROMPT-LINE")


async def test_control_end_participant_sender_dropped():
    """control:end is honored only from the backend's server-SDK relay — a
    room participant publishing one (any identity, even an hr- one) would
    unilaterally kill the session: dropped (P12 review)."""
    closed = asyncio.Event()
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    _wire_end_control(_FakeContext(room), closed)

    room.emit(
        "data_received",
        _Packet({"type": "control:end"}, identity="candidate-iv-1"),
    )
    room.emit(
        "data_received",
        _Packet({"type": "control:end"}, identity="hr-iv-1"),
    )
    await asyncio.sleep(0.05)
    assert not closed.is_set()

    # Only the backend's own relay (participant=None) ends the session.
    room.emit("data_received", _Packet({"type": "control:end"}))
    assert closed.is_set()


# --------------------------------------------------------------------------
# HR voice sidecar (P14 tier 2)
# --------------------------------------------------------------------------

_HR_UTTERANCE = "Let's pause a moment."
_CANDIDATE_ANSWER = "Leakage is target data in the features."
# Seeded finals: a blank one (must be skipped) then the real utterance with
# edge whitespace (must land stripped) — both emitted only at end_input.
_HR_FINALS = ["   ", f"  {_HR_UTTERANCE} "]


def _hr_mic_fakes(sid: str = "hr-tr-1"):
    """A subscribed hr-identity MICROPHONE publication triple (track,
    publication, participant) in the shapes _on_hr_track reads — the
    publication carries ``subscribed`` (the pinned rtc SDK's property, NOT
    ``is_subscribed``)."""
    track = SimpleNamespace(sid=sid)
    publication = SimpleNamespace(
        source=rtc.TrackSource.SOURCE_MICROPHONE,
        subscribed=True,
        track=track,
    )
    participant = SimpleNamespace(
        identity="hr-iv-1", track_publications={"pub-1": publication}
    )
    return track, publication, participant


async def test_hr_sidecar_final_lands_as_hr_turn_without_feeding_engine(
    monkeypatch,
):
    """P14 attribution (the tier-2 core guarantee): the sidecar transcribes
    the observer's mic into a role "hr" turn — recorded, published to the
    room, flushed to the backend — while never feeding the engine or the
    pacing clock. A candidate turn right after it counts exactly once for
    both; the hr turn counts for neither. The fake emits finals ONLY at
    end_input (the VAD tail commit), including one blank final — so this
    also proves the tail-commit lands and the blank is skipped."""
    monkeypatch.setattr(
        "app.agents.interview.agent.rtc.AudioStream", _FakeAudioStream
    )
    stt = _FakeSidecarSTT(_HR_FINALS)
    calls: list[str] = []
    room = _FakeRoom(calls)
    session = _FakeSession()
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _CountingClock(PacingSignal.ON_TRACK)
    driver = _SpyDriver()
    _wire_transcript(
        session, backend, "iv-1", transcript, clock, driver, room,
        hr_voice=HRVoiceSidecar(stt=stt, identity="hr-iv-1"),
    )

    # The observer publishes their mic after the worker connected.
    track, publication, participant = _hr_mic_fakes()
    room.emit("track_subscribed", track, publication, participant)
    await asyncio.sleep(0.05)  # let the pump/consume tasks land the hr turn
    # Then the candidate answers through the normal pipeline path.
    session.emit(
        "conversation_item_added", _ItemEvent("user", _CANDIDATE_ANSWER)
    )
    await asyncio.sleep(0.05)  # drain the publish + flush tasks

    # The hr utterance landed as an untagged role "hr" turn — exactly one
    # turn: the interim was skipped, the blank final was skipped, and the
    # real final (emitted only at end_input) landed stripped.
    assert [(t.role, t.content, t.kind) for t in transcript.turns()] == [
        ("hr", _HR_UTTERANCE, None),
        ("candidate", _CANDIDATE_ANSWER, None),
    ]
    # …published to the room final:true, untagged…
    hr_pub = [m for m in room.published if m.get("role") == "hr"]
    assert len(hr_pub) == 1
    assert hr_pub[0]["type"] == "ui:transcript"
    assert hr_pub[0]["final"] is True
    assert hr_pub[0]["text"] == _HR_UTTERANCE
    assert "question_id" not in hr_pub[0]
    assert "phase_id" not in hr_pub[0]
    assert f"ui:transcript:hr:True:{_HR_UTTERANCE}" in calls
    # …and flushed to the backend as role "hr" (same ts as the publish).
    assert [b["role"] for b in backend.appended] == ["hr", "candidate"]
    assert backend.appended[0]["content"] == _HR_UTTERANCE
    assert backend.appended[0]["ts"] == hr_pub[0]["ts"]

    # Attribution: only the candidate turn fed the clock and the engine.
    assert clock.activity == 1
    assert driver.candidate_turns == [_CANDIDATE_ANSWER]
    assert driver.agent_turns == []

    # The pump forwarded every frame and committed the tail.
    (stream,) = stt.streams
    assert stream.frames == 3
    assert stream.ended is True


async def test_hr_sidecar_wires_already_published_hr_mic(monkeypatch):
    """The observer may have joined (and published) before the worker
    connected: the wiring scan picks up their already-subscribed mic
    publication, mirroring RoomIO's own init scan."""
    monkeypatch.setattr(
        "app.agents.interview.agent.rtc.AudioStream", _FakeAudioStream
    )
    stt = _FakeSidecarSTT(_HR_FINALS)
    calls: list[str] = []
    room = _FakeRoom(calls)
    _track, publication, participant = _hr_mic_fakes()
    room.remote_participants = {"hr-iv-1": participant}
    backend = _FakeBackend()
    transcript = TranscriptLog()
    clock = _CountingClock(PacingSignal.ON_TRACK)
    _wire_transcript(
        _FakeSession(), backend, "iv-1", transcript, clock, None, room,
        hr_voice=HRVoiceSidecar(stt=stt, identity="hr-iv-1"),
    )
    await asyncio.sleep(0.05)  # the scan's pump/consume tasks land the turn

    assert len(stt.streams) == 1
    assert [(t.role, t.content) for t in transcript.turns()] == [
        ("hr", _HR_UTTERANCE)
    ]
    assert [b["role"] for b in backend.appended] == ["hr"]
    # No candidate spoke: nothing fed the clock.
    assert clock.activity == 0


async def test_hr_sidecar_drops_other_identities_sources_and_dupes(
    monkeypatch,
):
    """Only the pinned observer identity's MICROPHONE publications open a
    stream — and each track sid at most once (the room re-fires the event)."""
    monkeypatch.setattr(
        "app.agents.interview.agent.rtc.AudioStream", _FakeAudioStream
    )
    stt = _FakeSidecarSTT(None)
    room = _FakeRoom([])
    _wire_transcript(
        _FakeSession(), _FakeBackend(), "iv-1", TranscriptLog(),
        _StubClock(PacingSignal.ON_TRACK), None, room,
        hr_voice=HRVoiceSidecar(stt=stt, identity="hr-iv-1"),
    )

    track, publication, participant = _hr_mic_fakes()
    # The candidate's mic: wrong identity → ignored.
    room.emit(
        "track_subscribed", track, publication,
        SimpleNamespace(identity="candidate-iv-1", track_publications={}),
    )
    # The observer's screen-share audio: not a microphone → ignored.
    room.emit(
        "track_subscribed", track,
        SimpleNamespace(
            source=rtc.TrackSource.SOURCE_SCREENSHARE_AUDIO,
            subscribed=True, track=track,
        ),
        participant,
    )
    # The observer's mic: accepted — exactly one stream…
    room.emit("track_subscribed", track, publication, participant)
    # …and the re-fired event for the same sid must not double-wire it.
    room.emit("track_subscribed", track, publication, participant)
    await asyncio.sleep(0.05)

    assert len(stt.streams) == 1


async def test_hr_sidecar_rewires_after_resubscribe_of_same_sid(monkeypatch):
    """A dropped subscription re-fires track_subscribed with the SAME sid
    once it re-establishes (full reconnect / subscription revoke+restore).
    The unsubscribe handler must forget the sid so the re-subscribe wires a
    fresh stream — a permanent dedupe would silently kill HR transcription
    for the rest of the session (P14 review)."""
    monkeypatch.setattr(
        "app.agents.interview.agent.rtc.AudioStream", _FakeAudioStream
    )
    stt = _FakeSidecarSTT(_HR_FINALS)
    room = _FakeRoom([])
    transcript = TranscriptLog()
    _wire_transcript(
        _FakeSession(), _FakeBackend(), "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), None, room,
        hr_voice=HRVoiceSidecar(stt=stt, identity="hr-iv-1"),
    )

    track, publication, participant = _hr_mic_fakes()
    room.emit("track_subscribed", track, publication, participant)
    await asyncio.sleep(0.05)
    (first,) = stt.streams
    assert first.ended is True  # the first pump drained and committed
    assert [(t.role, t.content) for t in transcript.turns()] == [
        ("hr", _HR_UTTERANCE)
    ]

    # Subscription drops, then re-establishes with the SAME sid.
    room.emit("track_unsubscribed", track, publication, participant)
    room.emit("track_subscribed", track, publication, participant)
    await asyncio.sleep(0.05)

    # A fresh stream was wired and the utterance landed again.
    assert len(stt.streams) == 2
    assert stt.streams[1] is not first
    assert [t.role for t in transcript.turns()] == ["hr", "hr"]


async def test_no_sidecar_wiring_without_hr_voice():
    """Flag off (the default): no track_subscribed handler is registered at
    all — an observer mic, if one ever arrives, is simply not transcribed.
    Pipeline turns keep flowing unchanged."""
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    backend = _FakeBackend()
    transcript = TranscriptLog()
    _wire_transcript(
        session, backend, "iv-1", transcript,
        _StubClock(PacingSignal.ON_TRACK), None, room,
    )

    assert "track_subscribed" not in room.handlers
    session.emit("conversation_item_added", _ItemEvent("user", "Hi, ready."))
    await asyncio.sleep(0.05)
    assert [(t.role, t.content) for t in transcript.turns()] == [
        ("candidate", "Hi, ready.")
    ]
    assert [b["role"] for b in backend.appended] == ["candidate"]


def test_start_options_pins_candidate_only_on_real_dispatch():
    """P14 pin: real dispatch pins RoomIO to candidate-{id} — an observer
    joining first must never capture the pipeline link; console/dev mode
    starts unpinned (testers join with arbitrary identities)."""
    assert _start_options(True, "iv-7") == {
        "room_options": RoomOptions(participant_identity="candidate-iv-7")
    }
    assert _start_options(False, "iv-7") == {}


async def test_legacy_proctoring_still_counts_each_reminder(monkeypatch):
    # Pins the legacy path: with no ``episodes`` every spoken reminder is one violation.
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_PROCTOR_REMINDER_COOLDOWN", 0.0)
    monkeypatch.setattr(agent_module, "_PROCTOR_END_AFTER", 2)
    monkeypatch.setattr(agent_module, "_PROCTOR_MIC_ACK_TIMEOUT", 0.001)

    class _CountingBackend:
        def __init__(self) -> None:
            self.ended: list[str] = []

        async def end_interview(self, interview_id: str) -> None:
            self.ended.append(interview_id)

    session = _FakeSession()
    room = _FakeRoom(session.calls)
    closed, backend = asyncio.Event(), _CountingBackend()
    _wire_proctoring(
        session, _FakeContext(room), closed, asyncio.Event(), backend, "iv-1", "vi"
    )
    packet = _Packet({"type": "proctor:violation", "kind": "phone_detected", "severity": "high"})

    room.emit("data_received", packet)
    await _wait_for_call(session.calls, "publish:restore")
    await asyncio.sleep(0.02)  # the first reminder task finishes
    assert not closed.is_set()
    room.emit("data_received", packet)
    await asyncio.wait_for(closed.wait(), timeout=1.0)

    assert backend.ended == ["iv-1"]


# ---------------------------------------------------------------- HR live questions (en engine)

def _hr_items(room):
    sent = [m for m in room.published if m["type"] == "ui:hr_questions"]
    return sent[-1] if sent else None


async def test_hr_question_is_queued_at_the_end_of_its_phase_and_tracked(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room, "hr-iv")
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv")
    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")

    room.emit("data_received", _Packet({
        "type": "hr:queue_question", "id": "hr-1", "phase_id": "ph-quiz",
        "text": "  How do you   detect leakage? ",
    }))
    await asyncio.sleep(0)
    sent = _hr_items(room)
    assert sent["_to"] == ["hr-iv"]  # never broadcast: the candidate must not see it
    assert sent["items"] == [{"id": "hr-1", "text": "How do you detect leakage?",
                              "phase": "ph-quiz", "status": "queued"}]

    # Quiz-1 answered -> quiz-2 (still before the HR question: end of the phase).
    driver.note_candidate_turn("A real answer to the first question.")
    driver.note_agent_turn("Good.")
    await _wait_for_call(session.calls, f"say:True:{QUIZ_2}")
    driver.note_candidate_turn("A real answer to the second question.")
    driver.note_agent_turn("Thanks.")
    await _wait_for_call(session.calls, "say:True:How do you detect leakage?")
    await asyncio.sleep(0)
    assert _hr_items(room)["items"][0]["status"] == "asked"


async def test_hr_question_for_a_finished_phase_is_rejected(monkeypatch):
    import app.agents.interview.agent as agent_module

    monkeypatch.setattr(agent_module, "_REPROMPT_DATA", _DETERMINISTIC_LINES)
    session, driver, closed, reminding, _now = _make_driver()
    room = _FakeRoom(session.calls)
    driver.wire_room(room, "hr-iv")
    _wire_hr_control(session, _FakeContext(room), closed, reminding, driver, "iv")
    driver.start()
    await _wait_for_call(session.calls, f"say:True:{QUIZ_1}")
    for answer in ("First real answer here.", "Second real answer here."):
        driver.note_candidate_turn(answer)
        driver.note_agent_turn("Ok.")
        await asyncio.sleep(0.01)
    await _wait_for_call(session.calls, f"say:True:{QA_1}")

    room.emit("data_received", _Packet({
        "type": "hr:queue_question", "id": "hr-1", "phase_id": "ph-quiz", "text": "Late quiz question?",
    }))
    await asyncio.sleep(0)
    item = _hr_items(room)["items"][0]
    assert item["status"] == "rejected" and item["reason"] == "this part is already over"


async def test_hr_question_from_a_participant_or_without_engine():
    session = _FakeSession()
    room = _FakeRoom(session.calls)
    _wire_hr_control(session, _FakeContext(room), asyncio.Event(), asyncio.Event(), None, "iv")

    # A room participant (e.g. the candidate) cannot queue anything.
    room.emit("data_received", _Packet(
        {"type": "hr:queue_question", "id": "x", "phase_id": "p", "text": "t"}, identity="candidate-iv"))
    await asyncio.sleep(0)
    assert _hr_items(room) is None

    # No question engine (flag off): refused, to HR only.
    room.emit("data_received", _Packet(
        {"type": "hr:queue_question", "id": "hr-1", "phase_id": "ph-qa", "text": "Why us?"}))
    await asyncio.sleep(0)
    sent = _hr_items(room)
    assert sent["_to"] == ["hr-iv"] and sent["items"][0]["status"] == "rejected"
